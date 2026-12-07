import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { initI18n } from "../i18n";
import { ProjectNavigation } from "./ProjectNavigation";
import type { RailMember, RailView } from "../projectView";
import * as api from "../api";

initI18n();
beforeEach(() => {
  vi.restoreAllMocks();
});
afterEach(cleanup);

const member = (id: string, name: string, tenure: string, resident = false): RailMember => ({
  id, name, roleId: "editor", roleLabel: "内容编辑", kind: "cowork", tenure, status: "active",
  domain: "writing", archived: false, isResidentInstance: resident, done: 0, total: 1, artifacts: 0,
  sessionId: "",
});
// **W25（第 69 回合）**：`RailProject` 多了四个**只读投影**（暂停三件 ＋ 在跑的活数）——
// 夹具跟着补上（本件"同批迁移"的一处；`active` 项目就是空值，所以这一处是"补空字段"，不是改断言）。
const project = {
  id: "p1",
  title: "课程发布",
  workspace: "/workspace/course-work",
  status: "active",
  archived: false,
  pinned: false,
  pinnedAt: 0,
  pausedBy: "",
  pausedAt: 0,
  pausedReason: "",
  runningTasks: 0,
  members: [member("c", "阿主", "project"), member("m1", "编辑", "resident", true)],
  archivedMembers: [],
  artifacts: 0,
  needsYou: 0,
  tasksAccepted: 1,
  tasksTotal: 2,
  coordinatorId: "c",
  queuedTasks: [],
  interruptedTasks: [],
  taskItems: [
    { id: "t1", title: "整理课程讲稿", status: "accepted" },
    { id: "t2", title: "审核演示文稿", status: "running" },
  ],
};
const view: RailView = { projects: [project], residents: [], teamRows: [], needsYouTotal: 0 };

it("项目展开＝负责人 ＋ 员工（任务行不占左栏一层）；不再显示冗余滑块按钮，项目主页收进 ⋮ 菜单", () => {
  const open = vi.fn();
  render(<ProjectNavigation state="ready" view={view} onRefresh={vi.fn()} onOpen={open} />);
  expect(screen.queryByRole("radiogroup")).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
  // 旧的常显「项目详情」滑块按钮已移除
  expect(screen.queryByRole("button", { name: "课程发布 · 项目详情" })).toBeNull();
  // 展开的子行是成员（负责人一行 ＋ 员工一行）
  expect(screen.getByTestId("project-owner-line").textContent).toContain("阿主");
  expect(screen.getByTestId("project-owner-line").textContent).not.toContain("负责人");
  expect(screen.queryByTestId("project-owner-tenure")).toBeNull();
  expect(screen.getByTestId("project-owner-badge")).toBeTruthy();
  expect(screen.getByTestId("project-employee-line").textContent).toContain("编辑");
  expect(screen.getByTestId("project-employee-badge")).toBeTruthy();
  expect(screen.getByTestId("project-employee-resident-dot")).toBeTruthy();
  expect(screen.queryByTestId("project-employee-tenure")).toBeNull();
  expect(screen.getByTestId("project-employee-line").textContent).not.toContain("项目员工");
  expect(screen.getByTestId("project-employee-role").textContent).toBe(" · 内容编辑");
  expect(screen.getByTestId("project-employee-line").textContent).not.toContain("· ·");
  expect(screen.getByTestId("project-employee-line").textContent).not.toMatch(/\S·/);
  expect(screen.getByTestId("project-employee-line").textContent).toContain("· 内容编辑");
  // 任务行不再占左栏一层
  expect(screen.queryByText("整理课程讲稿")).toBeNull();
  expect(screen.queryByText("审核演示文稿")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "课程发布" }));
  expect(screen.queryByTestId("project-owner-line")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "课程发布" }));
  // 打开 ⋮ 菜单点击「项目主页」仍落同一个项目 id（携带 coordinatorId）
  fireEvent.click(screen.getByTestId("project-menu-p1"));
  fireEvent.click(screen.getByTestId("project-menu-details"));
  expect(open).toHaveBeenLastCalledWith("p1", undefined, "c");
});

it("项目标题只保留创建入口；没有成员时如实说，归档项目默认折叠不占当前导航并可展开恢复", async () => {
  const create = vi.fn();
  const unarchSpy = vi.spyOn(api, "unarchiveProject").mockResolvedValue({ ok: true, status: "active" });
  render(
    <ProjectNavigation
      state="ready"
      view={{
        ...view,
        projects: [
          { ...project, members: [], coordinatorId: "", taskItems: undefined },
          { ...project, id: "arch", title: "旧项目", status: "archived", archived: true },
        ],
      }}
      onRefresh={vi.fn()}
      onOpen={vi.fn()}
      onCreateProject={create}
    />,
  );
  expect(screen.getByText("这个项目还没有成员。")).toBeTruthy();
  expect(screen.queryByTestId("project-employee-line")).toBeNull();
  expect(screen.queryByTestId("project-owner-line")).toBeNull();
  expect(screen.queryByText("任务列表暂不可用")).toBeNull();
  // 默认折叠：不占主导航
  expect(screen.queryByText("旧项目")).toBeNull();
  const trigger = screen.getByTestId("project-new");
  expect(trigger.parentElement?.querySelectorAll("button")).toHaveLength(1);
  fireEvent.click(trigger);
  expect(create).toHaveBeenCalledTimes(1);
  expect(screen.getByText("课程发布")).toBeTruthy();

  // 展开「已归档项目 (1)」并通过 ⋮ 菜单一键取消归档
  fireEvent.click(screen.getByTestId("project-archived-toggle"));
  expect(screen.getByText("旧项目")).toBeTruthy();
  fireEvent.click(screen.getByTestId("project-menu-arch"));
  fireEvent.click(screen.getByTestId("project-menu-unarchive"));
  await waitFor(() => expect(unarchSpy).toHaveBeenCalledWith("arch"));
});

it("failed fetch does not claim there are no projects", () => {
  const retry = vi.fn();
  render(<ProjectNavigation state="error" view={null} onRefresh={retry} onOpen={vi.fn()} />);
  expect(screen.getByRole("status")).toBeTruthy();
  expect(screen.queryByText("暂无项目")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  expect(retry).toHaveBeenCalledTimes(1);
});

it("shows project activity only while the current running-task count is positive", () => {
  const open = vi.fn();
  const historicalProject = {
    ...project,
    needsYou: 2,
    members: project.members.map((person) => ({ ...person, sessionId: "old-attempt" })),
    taskItems: [{ id: "old-task", title: "Earlier delivery", status: "reported", session_id: "old-attempt" }],
  };
  const navigation = (runningTasks: number) => (
    <ProjectNavigation
      state="ready"
      view={{ ...view, projects: [{ ...historicalProject, runningTasks }] }}
      onRefresh={vi.fn()}
      onOpen={open}
    />
  );
  const result = render(navigation(2));
  expect(screen.getByTestId("project-running-p1")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "课程发布" }));
  expect(screen.queryByTestId("project-employee-line")).toBeNull();
  expect(screen.getByTestId("project-running-p1")).toBeTruthy();
  fireEvent.click(screen.getByTestId("project-menu-p1"));
  fireEvent.click(screen.getByTestId("project-menu-details"));
  expect(open).toHaveBeenLastCalledWith("p1", undefined, "c");

  result.rerender(navigation(0));
  expect(screen.queryByTestId("project-running-p1")).toBeNull();
  result.rerender(<ProjectNavigation state="ready" view={view} onRefresh={vi.fn()} onOpen={open} />);
  expect(screen.queryByTestId("project-running-p1")).toBeNull();
});

it("左栏选中态跟着右区：选中的那个人那一行才亮（没选谁就都不亮）", () => {
  const { container } = render(
    <ProjectNavigation
      state="ready"
      view={view}
      onRefresh={vi.fn()}
      onOpen={vi.fn()}
      selected={{ projectId: "p1", memberId: "m1" }}
    />,
  );
  expect(screen.getByTestId("project-employee-line").getAttribute("aria-current")).toBe("page");
  expect(screen.getByTestId("project-owner-line").getAttribute("aria-current")).toBeNull();
  cleanup();
  render(
    <ProjectNavigation
      state="ready"
      view={view}
      onRefresh={vi.fn()}
      onOpen={vi.fn()}
      selected={{ projectId: "p1", memberId: "c" }}
    />,
  );
  expect(screen.getByTestId("project-owner-line").getAttribute("aria-current")).toBe("page");
  expect(screen.getByTestId("project-employee-line").getAttribute("aria-current")).toBeNull();
  cleanup();
  render(<ProjectNavigation state="ready" view={view} onRefresh={vi.fn()} onOpen={vi.fn()} />);
  expect(container).toBeTruthy();
  expect(screen.getByTestId("project-owner-line").getAttribute("aria-current")).toBeNull();
  expect(screen.getByTestId("project-employee-line").getAttribute("aria-current")).toBeNull();
});

it("支持置顶排序、行内重命名与右键打开同一行菜单", async () => {
  const updateSpy = vi
    .spyOn(api, "updateProjectMetadata")
    .mockResolvedValue({ ok: true, status: "active" });
  const renamed = vi.fn();
  const second = { ...project, id: "p2", title: "置顶项目", pinned: true, pinnedAt: 100 };
  render(
    <ProjectNavigation
      state="ready"
      view={{ ...view, projects: [project, second] }}
      onRefresh={vi.fn()}
      onOpen={vi.fn()}
      onProjectRenamed={renamed}
    />,
  );
  // 置顶项目排在普通项目前面
  const rows = screen.getAllByTestId(/^project-row-/);
  expect(rows[0].getAttribute("data-testid")).toBe("project-row-p2");
  expect(rows[0].getAttribute("data-pinned")).toBe("1");
  expect(rows[1].getAttribute("data-testid")).toBe("project-row-p1");

  // 右键项目行打开同一行菜单并点击「置顶」
  fireEvent.contextMenu(screen.getByTestId("project-row-p1"));
  fireEvent.click(screen.getByTestId("project-menu-pin"));
  await waitFor(() => expect(updateSpy).toHaveBeenCalledWith("p1", { pinned: true }));

  // 行内重命名
  fireEvent.click(screen.getByTestId("project-menu-p1"));
  fireEvent.click(screen.getByTestId("project-menu-rename"));
  const input = screen.getByTestId("project-rename-input-p1") as HTMLInputElement;
  fireEvent.change(input, { target: { value: "课程发布 v2" } });
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(updateSpy).toHaveBeenCalledWith("p1", { title: "课程发布 v2" }));
  expect(renamed).toHaveBeenCalledWith("p1", "课程发布 v2");
});

it("删除项目弹层明确承诺不删本地文件，支持打开文件夹、改为归档和确认删除记录", async () => {
  const revealSpy = vi
    .spyOn(api, "revealProjectWorkspace")
    .mockResolvedValue({ ok: true, workspace: "/workspace/course-work" });
  const archiveSpy = vi.spyOn(api, "archiveProject").mockResolvedValue({ ok: true, status: "archived" });
  const deleteSpy = vi
    .spyOn(api, "deleteProject")
    .mockResolvedValue({ ok: true, workspace: "/workspace/course-work", workspace_preserved: true });
  const onDeleted = vi.fn();

  render(
    <ProjectNavigation
      state="ready"
      view={view}
      onRefresh={vi.fn()}
      onOpen={vi.fn()}
      onProjectDeleted={onDeleted}
    />,
  );

  // 打开删除确认弹层
  fireEvent.click(screen.getByTestId("project-menu-p1"));
  fireEvent.click(screen.getByTestId("project-menu-delete"));
  expect(screen.getByTestId("project-delete-modal")).toBeTruthy();
  expect(screen.getByTestId("project-delete-files-safe").textContent).toContain("不会删除本地文件夹中的任何文件");
  expect(screen.getByTestId("project-delete-workspace-path").textContent).toBe("/workspace/course-work");

  // 打开文件夹
  fireEvent.click(screen.getByTestId("project-delete-open-folder"));
  await waitFor(() => expect(revealSpy).toHaveBeenCalledWith("p1"));

  // 点击「改为归档」作为安全退路
  fireEvent.click(screen.getByTestId("project-delete-archive-instead"));
  await waitFor(() => expect(archiveSpy).toHaveBeenCalledWith("p1"));
  expect(screen.queryByTestId("project-delete-modal")).toBeNull();
  expect(deleteSpy).not.toHaveBeenCalled();

  // 重新打开弹层并确认「仅删除项目记录（保留文件）」
  fireEvent.click(screen.getByTestId("project-menu-p1"));
  fireEvent.click(screen.getByTestId("project-menu-delete"));
  fireEvent.click(screen.getByTestId("project-delete-confirm"));
  await waitFor(() => expect(deleteSpy).toHaveBeenCalledWith("p1"));
  expect(onDeleted).toHaveBeenCalledWith("p1");
  expect(screen.queryByTestId("project-delete-modal")).toBeNull();
});

it("删除被后端拒绝（如任务运行中）时在弹层内如实报错且不关闭弹层", async () => {
  vi.spyOn(api, "deleteProject").mockResolvedValue({
    ok: false,
    code: "project_running",
    error: "这个项目还有任务正在运行，请先停止正在执行的任务再删除项目记录",
  });
  const onDeleted = vi.fn();
  render(
    <ProjectNavigation
      state="ready"
      view={view}
      onRefresh={vi.fn()}
      onOpen={vi.fn()}
      onProjectDeleted={onDeleted}
    />,
  );
  fireEvent.click(screen.getByTestId("project-menu-p1"));
  fireEvent.click(screen.getByTestId("project-menu-delete"));
  fireEvent.click(screen.getByTestId("project-delete-confirm"));
  await waitFor(() => expect(screen.getByTestId("project-delete-error").textContent).toContain("正在运行"));
  expect(screen.getByTestId("project-delete-modal")).toBeTruthy();
  expect(onDeleted).not.toHaveBeenCalled();
});
