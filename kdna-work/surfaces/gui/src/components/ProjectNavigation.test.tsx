import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { initI18n } from "../i18n";
import { ProjectNavigation } from "./ProjectNavigation";
import type { RailMember, RailView } from "../projectView";
initI18n(); afterEach(cleanup);
const member = (id: string, name: string, tenure: string, resident = false): RailMember => ({
  id, name, roleId: "editor", roleLabel: "内容编辑", kind: "cowork", tenure, status: "active",
  domain: "writing", archived: false, isResidentInstance: resident, done: 0, total: 1, artifacts: 0,
  sessionId: "",
});
// **W25（第 69 回合）**：`RailProject` 多了四个**只读投影**（暂停三件 ＋ 在跑的活数）——
// 夹具跟着补上（本件"同批迁移"的一处；`active` 项目就是空值，所以这一处是"补空字段"，不是改断言）。
const project = {id:"p1", title:"课程发布",workspace:"/course",status:"active",archived:false,pausedBy:"",pausedAt:0,pausedReason:"",runningTasks:0,members:[member("c","阿主","project"),member("m1","编辑","resident",true)],archivedMembers:[],artifacts:0,needsYou:0,tasksAccepted:1,tasksTotal:2,coordinatorId:"c",queuedTasks:[],interruptedTasks:[], taskItems:[{id:"t1",title:"整理课程讲稿",status:"accepted"},{id:"t2",title:"审核演示文稿",status:"running"}]};
const view: RailView = {projects:[project],residents:[],teamRows:[],needsYouTotal:0};
it("项目展开＝负责人 ＋ 员工（任务行不占左栏一层）；详情按钮仍落同一个项目 id", () => {
 const open = vi.fn(); render(<ProjectNavigation state="ready" view={view} onRefresh={vi.fn()} onOpen={open}/>);
 expect(screen.queryByRole("radiogroup")).toBeNull(); expect(screen.queryByRole("checkbox")).toBeNull();
 // 展开的子行是成员（负责人一行 ＋ 员工一行）：负责人不带任期徽标，只展示头像与名称；
 // 员工展示 `名字 · 角色`（角色灰字），仅常驻成员在头像上点一颗绿点。
 expect(screen.getByTestId("project-owner-line").textContent).toContain("阿主");
 expect(screen.getByTestId("project-owner-line").textContent).not.toContain("负责人");
 expect(screen.queryByTestId("project-owner-tenure")).toBeNull();
 expect(screen.getByTestId("project-owner-badge")).toBeTruthy();
 expect(screen.getByTestId("project-employee-line").textContent).toContain("编辑");
 expect(screen.getByTestId("project-employee-badge")).toBeTruthy();
 expect(screen.getByTestId("project-employee-resident-dot")).toBeTruthy();
 expect(screen.queryByTestId("project-employee-tenure")).toBeNull();
 expect(screen.getByTestId("project-employee-line").textContent).not.toContain("项目员工");
 // 名字与角色不同时按 `projectView.memberRoleSuffixOf` 追加 ` · 内容编辑`。
 expect(screen.getByTestId("project-employee-role").textContent).toBe(" · 内容编辑");
 expect(screen.getByTestId("project-employee-line").textContent).not.toContain("· ·");
 expect(screen.getByTestId("project-employee-line").textContent).not.toMatch(/\S·/);
 expect(screen.getByTestId("project-employee-line").textContent).toContain("· 内容编辑");
 // 任务行不再占左栏一层
 expect(screen.queryByText("整理课程讲稿")).toBeNull(); expect(screen.queryByText("审核演示文稿")).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:"课程发布"})); expect(screen.queryByTestId("project-owner-line")).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:"课程发布"}));
 // 点击项目详情以负责人身份进入成员界面（入口携带 coordinatorId）
 fireEvent.click(screen.getByRole("button",{name:"课程发布 · 项目详情"})); expect(open).toHaveBeenLastCalledWith("p1", undefined, "c");
});
it("项目标题只保留创建入口；没有成员时如实说，归档项目不占当前导航", () => {
 const create = vi.fn();
 render(<ProjectNavigation state="ready" view={{...view,projects:[{...project,members:[],coordinatorId:"",taskItems:undefined},{...project,id:"arch",title:"旧项目",archived:true}]}} onRefresh={vi.fn()} onOpen={vi.fn()} onCreateProject={create}/>);
 expect(screen.getByText("这个项目还没有成员。")).toBeTruthy();
 expect(screen.queryByTestId("project-employee-line")).toBeNull();
 expect(screen.queryByTestId("project-owner-line")).toBeNull();
 expect(screen.queryByText("任务列表暂不可用")).toBeNull(); expect(screen.queryByText("旧项目")).toBeNull();
 const trigger=screen.getByTestId("project-new");
 expect(trigger.parentElement?.querySelectorAll("button")).toHaveLength(1);
 fireEvent.click(trigger);expect(create).toHaveBeenCalledTimes(1);
 expect(screen.getByText("课程发布")).toBeTruthy();
});
it("failed fetch does not claim there are no projects", () => {
  const retry=vi.fn();
  render(<ProjectNavigation state="error" view={null} onRefresh={retry} onOpen={vi.fn()}/>);
  expect(screen.getByRole("status")).toBeTruthy(); expect(screen.queryByText("暂无项目")).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"重试"}));expect(retry).toHaveBeenCalledTimes(1);
});

it("shows project activity only while the current running-task count is positive", () => {
  const open = vi.fn();
  const historicalProject = {
    ...project, needsYou: 2,
    members: project.members.map(person => ({ ...person, sessionId: "old-attempt" })),
    taskItems: [{ id: "old-task", title: "Earlier delivery", status: "reported", session_id: "old-attempt" }],
  };
  const navigation = (runningTasks: number) => <ProjectNavigation state="ready"
    view={{ ...view, projects: [{ ...historicalProject, runningTasks }] }}
    onRefresh={vi.fn()} onOpen={open} />;
  const result = render(navigation(2));
  expect(screen.getByTestId("project-running-p1")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "课程发布" }));
  expect(screen.queryByTestId("project-employee-line")).toBeNull();
  expect(screen.getByTestId("project-running-p1")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "课程发布 · 项目详情" }));
  expect(open).toHaveBeenLastCalledWith("p1", undefined, "c");

  // Active membership, pending decisions and an earlier attempt are not running work.
  result.rerender(navigation(0));
  expect(screen.queryByTestId("project-running-p1")).toBeNull();
  // A stale task-row snapshot must not override the authoritative aggregate either.
  result.rerender(<ProjectNavigation state="ready" view={view} onRefresh={vi.fn()} onOpen={open} />);
  expect(screen.queryByTestId("project-running-p1")).toBeNull();
});

// 左栏的选中态需与右区保持同步：选中某成员时高亮对应行，未选成员时不高亮。
it("左栏选中态跟着右区：选中的那个人那一行才亮（没选谁就都不亮）", () => {
  const { container } = render(
    <ProjectNavigation state="ready" view={view} onRefresh={vi.fn()} onOpen={vi.fn()}
      selected={{ projectId: "p1", memberId: "m1" }} />);
  expect(screen.getByTestId("project-employee-line").getAttribute("aria-current")).toBe("page");
  expect(screen.getByTestId("project-owner-line").getAttribute("aria-current")).toBeNull();
  cleanup();
  // 选的是负责人 ⇒ 亮的是负责人那一行（同一时刻只有一行）。
  render(<ProjectNavigation state="ready" view={view} onRefresh={vi.fn()} onOpen={vi.fn()}
    selected={{ projectId: "p1", memberId: "c" }} />);
  expect(screen.getByTestId("project-owner-line").getAttribute("aria-current")).toBe("page");
  expect(screen.getByTestId("project-employee-line").getAttribute("aria-current")).toBeNull();
  cleanup();
  // 不在员工面（没给 selected）⇒ 一行都不许亮（会话那边照旧）。
  render(<ProjectNavigation state="ready" view={view} onRefresh={vi.fn()} onOpen={vi.fn()} />);
  expect(container).toBeTruthy();
  expect(screen.getByTestId("project-owner-line").getAttribute("aria-current")).toBeNull();
  expect(screen.getByTestId("project-employee-line").getAttribute("aria-current")).toBeNull();
});
