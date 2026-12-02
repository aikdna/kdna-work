// 批次 1 单测：项目状态四态 ＋ 负责人看板的数据与形态 ＋ 第二张卡两形态互斥。
// 判据来源：规格 §1.13／§1.14（定稿 §11.1／§11.2）。
//
// **Owner 22:5x（结构更正）**：这张卡（以及整个员工面板）**不在右栏**——它属于**内容区自己的面板**
// （`EmployeePanel`）。右栏是**所有面共享的显示区**，保留工具入口，次要工具按需展开。
// 所以下面这些用例改成渲染面板，并**反向断言**：共享右栏里不再有卡列表。
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import i18n, { initI18n } from "./i18n";
import { blockedByOf, isStartable, isWaiting, projectBoardOf, projectStateKeyOf, projectStateOf,
         secondCardFormOf, startableTasksOf, subjectOfProjectDetail, memberWorkOf, recordTargetOf, canRespondToWorkRecord, isCurrentRunningWorkRecord, type ProjectDetailLike } from "./projectBoard";
import { EmployeePanel, ProjectBoard } from "./components/EmployeePanel";
import { RailDoors, type RailViewId } from "./components/RightRail";
initI18n();
afterEach(cleanup);

/** 面板的默认装配（每条用例只改关心的那几项）。 */
const panel = (extra: Record<string, unknown>) => (
  <EmployeePanel
    subject="coordinator"
    onOpenFace={() => {}}
    onOpenTask={() => {}}
    {...extra}
  />
);
void (null as unknown as RailViewId);

describe("projectStateOf —— 标题行状态 chip 的四态（全部由既有读数推导，不加后台字段）", () => {
  it("已归档：project.status === 'archived'（唯一权威枚举）", () => {
    expect(projectStateOf({ status: "archived", tasks: [{ status: "running", runs: [{}] }] })).toBe("archived");
  });

  it("运行中：有活正在跑", () => {
    expect(projectStateOf({ status: "active", tasks: [{ status: "queued", runs: [] }, { status: "running", runs: [{}] }] })).toBe("running");
  });

  it("任务已停止不等于项目生命周期已暂停", () => {
    expect(projectStateOf({ status: "active", tasks: [{ status: "interrupted", runs: [{}] }, { status: "queued", runs: [] }] })).toBe("stopped");
  });

  it("已建好·未运行：一件活都没跑过（所有 runs 都空）", () => {
    expect(projectStateOf({ status: "active", tasks: [{ status: "queued", runs: [] }, { status: "queued" }] })).toBe("unstarted");
  });

  it("任务均验收不等于项目归档或当前仍运行", () => {
    expect(projectStateOf({ status: "active", tasks: [{ status: "accepted", runs: [{}] }] })).toBe("settled");
  });

  it("没有项目时给'未运行'（空态不假装在跑）", () => {
    expect(projectStateOf(undefined)).toBe("unstarted");
    expect(projectStateOf(null)).toBe("unstarted");
  });

  it("四态各自映射到哪个词条：三条新词＋归档复用既有 archivedTag", () => {
    expect(projectStateKeyOf("unstarted")).toBe("projects.stateUnstarted");
    expect(projectStateKeyOf("running")).toBe("projects.stateRunning");
    expect(projectStateKeyOf("paused")).toBe("projects.statePaused");
    expect(projectStateKeyOf("archived")).toBe("projects.archivedTag");
  });
});

describe("projectBoardOf —— 负责人右栏第二张卡的数据（从既有 ProjectDetail 载荷算）", () => {
  const detail = {
    project: {
      tasks: [
        { id: "t1", title: "课程一", status: "running", assignee: "a1" },
        { id: "t2", title: "课程二", status: "reported", assignee: "a2" },
        { id: "t3", title: "课程三", status: "queued", assignee: "a1" },
      ],
      artifacts: [{ task_id: "t1" }, { task_id: "t1" }, { task_id: "t2" }],
    },
    members: [{ id: "a1", name: "编辑" }, { id: "a2", name: "设计师" }],
  };

  it("汇总＝共 N 件 · 在做 · 待你验收 · 未开始", () => {
    const b = projectBoardOf(detail);
    expect([b.total, b.running, b.awaiting, b.queued]).toEqual([3, 1, 1, 1]);
  });

  it("每件活一行＝活名·负责人·状态·产物数（产物按 task_id 归到那件活）", () => {
    const b = projectBoardOf(detail);
    expect(b.rows.map((r) => [r.title, r.owner, r.status, r.artifacts])).toEqual([
      ["课程一", "编辑", "running", 2],
      ["课程二", "设计师", "reported", 1],
      ["课程三", "编辑", "queued", 0],
    ]);
  });

  it("负责人查不到时给空串（界面回落到既有占位文案，不在这里造词）", () => {
    const b = projectBoardOf({ project: { tasks: [{ id: "t9", title: "无主", status: "queued" }], artifacts: [] }, members: [] });
    expect(b.rows[0].owner).toBe("");
  });

  it("没有载荷时给空看板（不假装有活）", () => {
    // 同批迁移（W14③，2026-09-27）：空看板现在也带 `unassigned`（＝0，不假装有活）。
    expect(projectBoardOf(undefined)).toEqual({ total: 0, running: 0, awaiting: 0, queued: 0, unassigned: 0, rows: [] });
  });
});

describe("⑨ 项目两态（批次 2 的指定判别）：喂'无派出'与'有派出'两份事实", () => {
  it("无派出（一件活都没跑过）⇒ 已建好·未运行", () => {
    expect(projectStateOf({ status: "active", tasks: [{ status: "queued", runs: [] }] })).toBe("unstarted");
    expect(projectStateKeyOf(projectStateOf({ status: "active", tasks: [{ status: "queued", runs: [] }] }))).toBe("projects.stateUnstarted");
  });
  it("有派出（跑过／正在跑）⇒ 运行中", () => {
    expect(projectStateOf({ status: "active", tasks: [{ status: "running", runs: [{}] }] })).toBe("running");
    expect(projectStateKeyOf(projectStateOf({ status: "active", tasks: [{ status: "running", runs: [{}] }] }))).toBe("projects.stateRunning");
  });
});

describe("secondCardFormOf —— 第二张卡两形态互斥（负责人＝看板／员工＝他手上的活）", () => {
  it("负责人 ⇒ 看板", () => expect(secondCardFormOf("coordinator")).toBe("board"));
  it("员工 ⇒ 他手上的活（不给全局看板）", () => expect(secondCardFormOf("employee")).toBe("own-tasks"));
  it("未知对象不默认放看板（避免越权看全局）", () => expect(secondCardFormOf(undefined)).toBe("own-tasks"));
});

describe("ProjectBoard —— 看板的屏上形态（负责人视图；与员工视图互斥）", () => {
  const detail = {
    project: {
      tasks: [
        { id: "t1", title: "课程一", status: "running", assignee: "a1" },
        { id: "t2", title: "课程二", status: "reported", assignee: "a2" },
      ],
      artifacts: [{ task_id: "t1" }],
    },
    members: [{ id: "a1", name: "编辑" }, { id: "a2", name: "设计师" }],
  };

  it("汇总行＝共 N 件 · 在做 · 待你验收 · 未开始", () => {
    render(<ProjectBoard subject="coordinator" detail={detail} onOpenTask={() => {}} />);
    const summary = screen.getByTestId("board-summary").textContent || "";
    expect(summary).toContain("2");
    expect(summary).toContain("在做");
    expect(summary).toContain("待你验收");
    expect(summary).toContain("未开始");
  });

  it("每件活一行含 负责人＋状态＋产物数", () => {
    render(<ProjectBoard subject="coordinator" detail={detail} onOpenTask={() => {}} />);
    expect(screen.getByTestId("board-owner-t1").textContent).toBe("编辑");
    expect(screen.getByTestId("board-row-t1").textContent).toContain("进行中");
    expect(screen.getByTestId("board-artifacts-t1").textContent).toContain("1");
    expect(screen.getByTestId("board-owner-t2").textContent).toBe("设计师");
  });

  it("点一行 ⇒ 切左边（回调拿到那件活的 id，不新开页面）", () => {
    const opened: string[] = [];
    render(<ProjectBoard subject="coordinator" detail={detail} onOpenTask={(id) => opened.push(id)} />);
    fireEvent.click(screen.getByTestId("board-row-t2"));
    expect(opened).toEqual(["t2"]);
  });

  it("员工视图**不出现**全局看板（同一时刻只有一种形态）", () => {
    const { container } = render(<ProjectBoard subject="employee" detail={detail} onOpenTask={() => {}} />);
    expect(container.querySelector('[data-testid="project-board"]')).toBeNull();
    expect(screen.queryByTestId("board-summary")).toBeNull();
  });

  it("没有活时给既有空态文案（不假装有活）", () => {
    render(<ProjectBoard subject="coordinator" detail={undefined} onOpenTask={() => {}} />);
    expect(screen.getByTestId("board-summary").textContent).toContain("0");
    expect(screen.getByText("暂无任务")).toBeTruthy();
  });
});

// 保持 `vi` 被使用（本文件目前没有 spy；留一行防未用导入告警）。
void vi;

// ⑨ 员工面（对象视图）的三条正例。**Owner 22:5x 改了它的位置**：卡序在**内容区的面板**里，
// 不在右栏；右栏回共享显示区（恒基线形状）——这里把两边都钉住。
describe("⑨ 员工面的三条正例：卡序/doors 在内容区面板、看板、权限记录仍可达", () => {
  const detail = {
    project: { tasks: [{ id: "t1", title: "课程一", status: "running", assignee: "a1" }], artifacts: [{ task_id: "t1" }] },
    members: [{ id: "a1", name: "编辑" }],
  };

  it("① 面板按人换内容：**员工＝他手上的活**（负责人那一面是名单）＋ 产物；共享右栏＝那七扇门", () => {
    render(panel({ detail, subject: "employee", memberId: "a1" }));
    expect(screen.getByTestId("employee-panel")).toBeTruthy();
    for (const card of ["tasks", "artifacts"]) expect(screen.getByTestId(`employee-panel-card-${card}`)).toBeTruthy();
    expect(screen.queryByTestId("employee-panel-card-awaiting")).toBeNull();   // 没有待回应 ⇒ 第一张不出现
    // **"更多"不在这里**（Owner 23:1x 逐字：面板区域不需要更多——更多是在统一浏览器区域）
    expect(screen.queryByTestId("employee-panel-card-more")).toBeNull();
    expect(screen.getByTestId("rail-door-artifacts")).toBeTruthy();
    // ⑤ 「项目详情」是**负责人那一面**的第一条（员工那一面没有它）——能力不丢、入口仍可达。
    expect(screen.queryByTestId("rail-door-project")).toBeNull();
    cleanup();
    render(panel({ detail, subject: "coordinator", memberId: "a1" }));
    expect(screen.getByTestId("rail-door-project")).toBeTruthy();
    cleanup();
    // The shared launcher keeps all seven destinations. The simplified design removes
    // the standing note and puts secondary tools behind the visible More tools disclosure.
    const onOpen = vi.fn();
    render(<RailDoors count={0} showArtifacts onOpen={onOpen} label={(id) => id} />);
    expect(screen.getByRole("heading", { name: i18n.t("rail.tools") })).toBeTruthy();
    expect(screen.queryByTestId("rail-doors-note")).toBeNull();
    const more = screen.getByText(i18n.t("rail.moreTools"));
    expect(more.closest("details")).toHaveProperty("open", false);
    for (const id of ["artifacts", "files", "terminal", "browser"]) {
      expect(screen.getByRole("button", { name: id })).toBeTruthy();
    }
    fireEvent.click(more);
    expect(more.closest("details")).toHaveProperty("open", true);
    for (const id of ["artifacts", "files", "kdna", "plan", "terminal", "browser", "review"]) {
      const door = screen.getByRole("button", { name: id });
      expect(door.getAttribute("data-testid")).toBe(`rail-door-${id}`);
      fireEvent.click(door);
      expect(onOpen).toHaveBeenLastCalledWith(id);
    }
    expect(screen.queryByTestId("rail-card-list")).toBeNull();
    expect(screen.queryByTestId("rail-door-project")).toBeNull();
  });

  it("② 负责人那一面＝**项目员工名单**（一行一个人，点一下切到他的界面）＋**看板块**（V run95 修）", () => {
    const opened: string[] = [];
    render(panel({
      detail: { ...detail, members: [{ id: "a1", name: "编辑", role: "coordinator", kind: "coordinator", role_title: "项目负责人" }, { id: "a2", name: "课程设计", role_title: "课程设计" }] },
      subject: "coordinator", memberId: "a1", onOpenMember: (id: string) => opened.push(id),
    }));
    // **V run95（2026-09-27）**：改前这条是 `toBeNull()`——它把"看板在负责人面不可达"当成了正确行为
    // （卡只给员工、看板分支只给负责人 ⇒ 屏上永远点不到）。现在负责人面**有**「任务」卡＝看板。
    expect(within(screen.getByTestId("employee-panel-card-tasks")).getByTestId("project-board")).toBeTruthy();
    const list = screen.getByTestId("employee-panel-members");
    expect(list.textContent).toContain("课程设计");
    expect(list.textContent).not.toContain("编辑");                          // 他自己不必在名单里再出现一次
    fireEvent.click(screen.getByTestId("panel-member-a2"));
    expect(opened).toEqual(["a2"]);
  });

  it("③ 权限记录仍可达：**统一显示区**里 review 那扇门在位（AccessSection 没有移出即消失）", () => {
    // 身份浮层（标题「⋯」）本批未做（见 RightRail 的头注与规格 §1.13），所以"权限记录仍可达"这一条
    // 今天就靠这扇门成立：review ＝ AccessSection（权限/授权记录）；它在**所有面共享的显示区**里，
    // 不许"移出即消失"。
    render(<RailDoors count={0} showArtifacts onOpen={() => {}} label={(id) => id} />);
    expect(screen.getByTestId("rail-door-review")).toBeTruthy();
  });
});

// ⑭ 看板这件**能力**（数据＋每行三列）仍在（`ProjectBoard` 自己的单测）——它今天只在**项目那一面**看，
//    不再挂在员工/负责人的面板里（Owner 23:4x：负责人那一面放的是**项目员工名单**）。
describe("⑭ 看板（组件级：汇总行 ＋ 每行三列；点一行切左边）", () => {
  const detail = {
    project: {
      tasks: [
        { id: "t1", title: "课程一", status: "running", assignee: "a1" },
        { id: "t2", title: "课程二", status: "reported", assignee: "a2" },
      ],
      artifacts: [{ task_id: "t1" }],
    },
    members: [{ id: "a1", name: "编辑" }, { id: "a2", name: "设计师" }],
  };
  it("有载荷 ⇒ 汇总行 + 每行三列（负责人/状态/产物数）", () => {
    render(<ProjectBoard subject="coordinator" detail={detail} onOpenTask={() => {}} />);
    expect(screen.getByTestId("project-board")).toBeTruthy();
    expect(screen.getByTestId("board-summary").textContent).toContain("2");
    expect(screen.getByTestId("board-owner-t1").textContent).toBe("编辑");
    expect(screen.getByTestId("board-row-t2").textContent).toContain("待验收");
    expect(screen.getByTestId("board-artifacts-t1").textContent).toContain("1");
  });

  it("点看板一行 ⇒ 切左边（回调拿到那件活的 id）", () => {
    const opened: string[] = [];
    render(<ProjectBoard subject="coordinator" detail={detail} onOpenTask={(id: string) => opened.push(id)} />);
    fireEvent.click(screen.getByTestId("board-row-t2"));
    expect(opened).toEqual(["t2"]);
  });

  it("**员工形态不出现全局看板**；负责人的面板里给的是名单（没有名单就如实说没有）", () => {
    const a = render(<ProjectBoard subject="employee" detail={detail} onOpenTask={() => {}} />);
    expect(a.container.querySelector('[data-testid="project-board"]')).toBeNull();
    cleanup();
    // 没有载荷 ⇒ 不硬造假看板（也没有「任务」卡——`panelCardsOf` 的 `hasDetail` 那一支）；
    // 负责人的面板里给的是名单（没有名单就如实说没有）。
    render(panel({ subject: "coordinator" }));
    expect(screen.queryByTestId("project-board")).toBeNull();
    expect(screen.queryByTestId("employee-panel-card-tasks")).toBeNull();
    expect(screen.getByTestId("employee-panel-members-empty")).toBeTruthy();
    expect(screen.getByTestId("employee-panel-card-artifacts")).toBeTruthy();  // 剩下的那张照旧在
  });
});

// ⑭b（Owner 22:3x）：**员工形态的第二张卡＝他手上的活**。要挡的错是"有标题、没内容"的空壳卡，
// 以及"点谁都是同一份全局看板"。过滤只有一处（`ownTasksOf`），与左边那张员工卡读同一份。
describe("⑭b 员工形态第二张卡＝他手上的活", () => {
  const detail = {
    project: {
      tasks: [
        { id: "t1", title: "课程一", status: "queued", assignee: "a2" },
        { id: "t2", title: "课程二", status: "running", assignee: "a2" },
        { id: "t3", title: "课程三", status: "queued", assignee: "a1" },
      ],
      artifacts: [],
    },
    members: [
      { id: "a1", name: "总指挥", role: "coordinator", kind: "coordinator", role_title: "项目负责人" },
      { id: "a2", name: "课程设计", role: "designer", kind: "specialist", role_title: "课程设计" },
      { id: "a3", name: "独立检查", role: "checker", kind: "specialist", role_title: "独立检查" },
    ],
  };
  it("列的是**派给他的**活，别人的活不进这张卡；点一行 ⇒ 切左边", () => {
    const opened: string[] = [];
    render(panel({ detail, subject: "employee", memberId: "a2", onOpenTask: (id: string) => opened.push(id) }));
    expect(screen.queryByTestId("project-board")).toBeNull();        // 员工形态不给全局看板
    const list = screen.getByTestId("rail-own-tasks");
    expect(list.textContent).toContain("课程一");
    expect(list.textContent).toContain("课程二");
    expect(list.textContent).not.toContain("课程三");                 // 派给别人的
    fireEvent.click(screen.getByTestId("own-task-t2"));
    expect(opened).toEqual(["t2"]);
  });

  it("他没有活时如实说没有（不画一张只有标题的空壳卡）", () => {
    render(panel({ detail, subject: "employee", memberId: "a3" }));
    // a3 手上没有活 ⇒ 这张卡说"没有活"，不把项目的活（在 a1／a2 名下）塞给他。
    expect(screen.getByTestId("rail-own-tasks-empty")).toBeTruthy();
    expect(screen.queryByTestId("rail-own-tasks")).toBeNull();
  });
});

// **W14③（2026-09-27）**：看板里的**无主**读数（与后端 `battle_map.unassigned`／`/v1/projects/{id}` 的
// `unassigned` 同一口径）⇒ "**总 ＝ Σ各成员手上的 ＋ 无主**"在**这一处**可核（只加读数，不改界面）。
describe("W14③ 看板里的无主读数", () => {
  const detail = {
    project: {
      tasks: [
        { id: "t1", title: "甲那条线", status: "queued", assignee: "a1" },
        { id: "t2", title: "没人接的那条", status: "queued", assignee: "" },
      ],
      artifacts: [],
    },
    members: [{ id: "a1", name: "甲", progress: { done: 0, total: 1 } }],
    unassigned: 1,
  };

  it("载荷给了 `unassigned` 就用它；总 ＝ Σ各成员 ＋ 无主", () => {
    const board = projectBoardOf(detail as never);
    expect(board.unassigned).toBe(1);
    expect(board.total).toBe(2);
    const perMember = detail.members.reduce((n, m) => n + (m.progress?.total || 0), 0);
    expect(board.total).toBe(perMember + board.unassigned);   // 恒等式：一处可核
    expect(board.rows.find((r) => r.id === "t2")!.owner).toBe("");   // 无主那行没有负责人
  });

  it("载荷没给那个数时，按「没有负责人的行」自己数（口径一致）", () => {
    const board = projectBoardOf({ ...detail, unassigned: undefined } as never);
    expect(board.unassigned).toBe(1);
  });
});

// **第 20 回合（2026-09-27）· A1 口径**：依赖边**只有一个推导点**（本文件）——**同一个岗位**（`role_id`；
// 没给岗位就看负责人）成一条链，**不同岗位／不同人之间没有依赖** ⇒ 可以同时开工（"全队开工"）。
// 今天的生成器正是一个阶段一件活、各阶段岗位不同；课堂模板里 `course-designer` 出现两次 ⇒ 就有"等待"。
describe("依赖等待（Q2＝甲 / A1）：同岗位成链、不同岗位并行", () => {
  const tasks = [
    { id: "t1", title: "体系设计", status: "running", assignee: "a2", role_id: "course-designer" },
    { id: "t2", title: "逐讲设计", status: "queued", assignee: "a3", role_id: "course-designer" },
    { id: "t3", title: "讲稿", status: "queued", assignee: "a4", role_id: "script-writer" },
    { id: "t4", title: "PPT", status: "queued", assignee: "a5", role_id: "deck-maker" },
  ];
  const detail = { project: { tasks, artifacts: [] }, members: [] };

  it("同一条链里前面那件没干完 ⇒ 后面那件**等它**（等待〈前件〉完成）", () => {
    expect(blockedByOf(detail, "t2")?.id).toBe("t1");
    expect(isWaiting(detail, "t2")).toBe(true);
    expect(isStartable(detail, "t2")).toBe(false);          // **不硬派**
  });

  it("不同岗位／不同人 ⇒ **没有依赖，可以同时开工**（这就是「全队开工」）", () => {
    expect(blockedByOf(detail, "t3")).toBeUndefined();
    expect(blockedByOf(detail, "t4")).toBeUndefined();
    expect(startableTasksOf(detail).map((t) => t.id)).toEqual(["t3", "t4"]);   // ≥2 件同时能开工
  });

  it("前件**干完了**（reported／accepted）⇒ 同链下一件成为「能开工的活」", () => {
    const done = { ...detail, project: { ...detail.project,
      tasks: tasks.map((t) => (t.id === "t1" ? { ...t, status: "reported" } : t)) } };
    expect(blockedByOf(done, "t2")).toBeUndefined();
    expect(isStartable(done, "t2")).toBe(true);
    expect(startableTasksOf(done).map((t) => t.id)).toEqual(["t2", "t3", "t4"]);
  });
});

// **Owner 2026-09-27（F-13／F-14／F-15）**：**看板行**也走同一条显示规则——
// 角色词只认 `roles[].title`（载荷 `role_title`）；**名字===角色 ⇒ 只显示名字**。
describe("F-13／F-14／F-15：看板行的负责人怎么念", () => {
  const board = (name: string, roleTitle: string) => ({
    project: { tasks: [{ id: "t1", title: "课程一", status: "running", assignee: "a1" }], artifacts: [] },
    members: [{ id: "a1", name, role_title: roleTitle }],
  });

  it("名字≠角色 ⇒ `名字 · 角色`", () => {
    render(<ProjectBoard subject="coordinator" detail={board("小王", "撰写") as never} onOpenTask={() => {}} />);
    expect(screen.getByTestId("board-owner-t1").textContent).toBe("小王 · 撰写");
  });

  it("名字===角色 ⇒ **只显示名字**（不重复）；role_title 为空也不编", () => {
    render(<ProjectBoard subject="coordinator" detail={board("撰写", "撰写") as never} onOpenTask={() => {}} />);
    expect(screen.getByTestId("board-owner-t1").textContent).toBe("撰写");
    cleanup();
    render(<ProjectBoard subject="coordinator" detail={board("小王", "") as never} onOpenTask={() => {}} />);
    expect(screen.getByTestId("board-owner-t1").textContent).toBe("小王");
  });
});

// **第 32 回合 · 判定唯一点＝服务端**：载荷给了 `blocked_by`/`startable` ⇒ 客户端**只读**它们
// （只有旧载荷才回落本地那条同口径推导）。
describe("第 32 回合：依赖判定先读服务端载荷", () => {
  const withPayload = { project: { tasks: [
    { id: "t1", title: "第一章", status: "queued", assignee: "a1", role_id: "script",
      blocked_by: null, startable: true },
    { id: "t2", title: "第二章", status: "queued", assignee: "a1", role_id: "script",
      blocked_by: { id: "t1", title: "第一章" }, startable: false },
    // 服务端说"能开工"、但本地按顺序会判"被挡着"——**以服务端为准**（唯一点的证据）
    { id: "t3", title: "第三章", status: "queued", assignee: "a1", role_id: "script",
      blocked_by: null, startable: true },
  ], artifacts: [] }, members: [] };

  it("`blocked_by`/`startable` 在载荷里 ⇒ 客户端只读（本地推导不覆盖）", () => {
    expect(blockedByOf(withPayload as never, "t2")?.title).toBe("第一章");
    expect(isWaiting(withPayload as never, "t2")).toBe(true);
    expect(isStartable(withPayload as never, "t3")).toBe(true);          // 服务端说能 ⇒ 能
    expect(startableTasksOf(withPayload as never).map((t) => t.id)).toEqual(["t1", "t3"]);
  });
});

it("uses the project's coordinator pointer even when the member has a custom role", () => {
  const detail = {project:{coordinator_agent_id:"lead"},members:[{id:"lead",name:"Lead",role:"custom-planner"}]};
  expect(subjectOfProjectDetail(detail,"lead")).toBe("coordinator");
  expect(subjectOfProjectDetail(detail,"other")).toBe("employee");
});

// §8.6: project lifecycle and current execution are separate. Historical runs are not live work.
describe("project lifecycle truth",()=>{
  it("retains an explicitly paused project even when every task is still queued",()=>{
    expect(projectStateOf({status:"paused",tasks:[{status:"queued"}]})).toBe("paused");
  });
  it("never calls an accepted historical execution currently running",()=>{
    expect(projectStateOf({status:"active",tasks:[{status:"accepted",runs:[{}]}]})).not.toBe("running");
  });
  it("all reported tasks are awaiting review rather than live execution",()=>{
    expect(projectStateOf({status:"active",tasks:[{status:"reported",runs:[{}]}]})).toBe("awaiting");
  });
});
it("an ended member remains addressable from the project's archived roster for history",async()=>{
 const {memberOf}=await import("./projectBoard");
 expect(memberOf({members:[],archived_members:[{id:"old",name:"Former employee",status:"ended",conversation_session_id:"p#old#conversation",conversation_writable:false}]},"old")?.conversation_session_id).toBe("p#old#conversation");
});

describe("employee execution source ownership",()=>{
 const source={projectId:"p",memberId:"A",taskId:"t",sessionId:"p#A#t#1"};
 const value=():ProjectDetailLike=>({project:{id:"p",status:"active",tasks:[{id:"t",title:"原工作",assignee:"A",status:"running",runs:[{session_id:source.sessionId,status:"running"}]}]},members:[{id:"A",name:"甲",status:"active",conversation_writable:true},{id:"B",name:"乙",status:"active",conversation_writable:true}]});
 it("derives the original employee from the exact stored attempt even after a handoff",()=>{
  const detail=value();detail.project!.tasks![0].assignee="B";
  detail.project!.tasks![0].runs!.push({session_id:"p#B#t#2",status:"running"});
  expect(memberWorkOf(detail,"A").map(row=>[row.currentAssignment,row.records.map(record=>record.target)])).toEqual([[false,[source]]]);
  expect(memberWorkOf(detail,"B")[0].records[0].target.memberId).toBe("B");
  expect(recordTargetOf(detail,"t",source.sessionId)).toEqual(source);expect(canRespondToWorkRecord(detail,source)).toBe(false);
 });
 it("rejects mismatched or missing provenance instead of guessing from current assignee",()=>{
  const detail=value();detail.project!.tasks![0].runs!.push(...["foreign#A#t#1","p#A#other#1","p#unknown#t#1","p#A#t#","p#A#t#1#extra"].map(session_id=>({session_id})));
  expect(memberWorkOf(detail,"A")[0].records.map(record=>record.target.sessionId)).toEqual([source.sessionId]);
  expect(recordTargetOf(detail,"t","p#A#t#not-recorded")).toBeUndefined();
 });
 it.each(["paused","archived","ended"])("keeps %s member history without response authority",status=>{
  const detail=value();detail.members![0].status=status;
  expect(recordTargetOf(detail,"t",source.sessionId)).toEqual(source);expect(canRespondToWorkRecord(detail,source)).toBe(false);
 });
 it("requires all current assignment, lifecycle, latest attempt and writable qualifications",()=>{
  expect(canRespondToWorkRecord(value(),source)).toBe(true);
  const mutations:Array<(detail:ProjectDetailLike)=>void>=[
   detail=>{detail.project!.status="paused";},detail=>{detail.project!.status="archived";},
   detail=>{detail.members![0].archived=true;},detail=>{detail.members![0].conversation_writable=false;},
   detail=>{detail.project!.tasks![0].status="reported";},detail=>{detail.project!.tasks![0].runs![0].status="reported";},
   detail=>{detail.project!.tasks![0].runs!.push({session_id:"p#A#t#2",status:"running"});},
   detail=>{detail.project!.tasks![0].assignee="B";},
  ];
  for(const mutate of mutations){const detail=value();mutate(detail);expect(canRespondToWorkRecord(detail,source)).toBe(false);expect(memberWorkOf(detail,"A")[0].records.length).toBeGreaterThan(0);}
 });
 it("still observes managed live work without granting conversation or Inbox write authority",()=>{
  const detail=value();detail.members![0].conversation_writable=false;
  expect(isCurrentRunningWorkRecord(detail,source)).toBe(true);expect(canRespondToWorkRecord(detail,source)).toBe(false);
 });
 it("retains an archived original member's readable provenance",()=>{
  const detail=value();detail.archived_members=[{...detail.members![0],status:"ended",archived:true}];detail.members=detail.members!.slice(1);
  expect(recordTargetOf(detail,"t",source.sessionId)).toEqual(source);expect(canRespondToWorkRecord(detail,source)).toBe(false);
 });
});
