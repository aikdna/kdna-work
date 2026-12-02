// **W4（2026-09-27）**「产物」卡接真读数（`members[].artifacts`；后端 `manager.py:6447` 现算）。
//
// 判据面＝**卡上那个读数**（今天以**可核锚点** `data-artifacts` 呈现——可见的那一位要等 Owner 批，
// 因为这一格今天没有数字位、界面又已冻结）：
//   · 有产物 ⇒ 数字与载荷**逐位一致**；
//   · 没有产物 ⇒ **如实写 0**（不留空壳、不编）；
//   · **没选中人 ⇒ 不挂这个锚点**（不对"整个项目"冒充"他的产物数"）。
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import { EmployeePanel } from "./EmployeePanel";

initI18n();
afterEach(cleanup);

// 无障碍名＝**既有词条 ＋ 这一行是谁**（第 17 回合）。这里按**当前语言**拼，不写死某一侧的字面。
const named = (key: string, who: string) => `${i18n.t(key)} ${who}`;

const detail = (artifacts: number | undefined, withMember = true) => ({
  project: { tasks: [], artifacts: [] },
  members: withMember
    ? [{ id: "a2", name: "课程设计师", role: "designer", kind: "specialist", role_title: "课程设计", artifacts }]
    : [],
});

const show = (data: ReturnType<typeof detail>, memberId = "a2") =>
  render(<EmployeePanel detail={data as never} subject="employee" memberId={memberId}
                        onOpenFace={() => {}} onOpenTask={() => {}} />);

describe("W4 面板「产物」卡的读数（接既有载荷，不新增元素/文案/布局）", () => {
  it("有产物 ⇒ 卡上的读数＝该成员在载荷里的产物数（逐位一致）", () => {
    show(detail(3));
    const card = screen.getByTestId("employee-panel-card-artifacts");
    expect(card.getAttribute("data-artifacts")).toBe("3");
  });

  it("没有产物 ⇒ 如实写 0（不留空壳、不编）；字段缺省也算 0", () => {
    show(detail(0));
    expect(screen.getByTestId("employee-panel-card-artifacts").getAttribute("data-artifacts")).toBe("0");
    cleanup();
    show(detail(undefined));
    expect(screen.getByTestId("employee-panel-card-artifacts").getAttribute("data-artifacts")).toBe("0");
  });

  it("没选中人 ⇒ **不挂**这个读数（不拿整个项目的数字冒充某个人的）", () => {
    show(detail(5, false), "");
    expect(screen.getByTestId("employee-panel-card-artifacts").getAttribute("data-artifacts")).toBeNull();
  });
});

// **D-17（Owner 2026-09-27 07:0x 裁）**：负责人面板的**加人／改名／删除＋二次确认**（走 W3 既有后端路由）；
// **D-16**：用户发起的动作失败 ⇒ **屏上如实显示后端那句原因**；**W4**：产物数字位（0 也写 0）。
describe("D-17 负责人面板的三个动作（加人／改名／删除＋二次确认）", () => {
  const withTeam = {
    project: { tasks: [], artifacts: [], roles: [{ id: "writer", title: "撰写" }, { id: "designer", title: "设计" }] },
    members: [
      { id: "a1", name: "负责人", role: "coordinator", kind: "coordinator", role_title: "项目负责人", artifacts: 2 },
      { id: "a2", name: "小王", role: "writer", kind: "specialist", role_title: "撰写", artifacts: 3 },
    ],
  };
  const show = (extra: Record<string, unknown> = {}) =>
    render(<EmployeePanel detail={withTeam as never} subject="coordinator" memberId="a1"
                          onOpenFace={() => {}} onOpenTask={() => {}} {...extra} />);
  /** **F-17（Owner 2026-09-27）**：行内动作收进 **hover 才出的 ⋮**（右键打开的是**同一个**菜单）
   *  ⇒ 测试走真实路径：先开菜单，再点菜单项（原来那两个按钮是常显的，现在不是了）。 */
  const openRowMenu = (id: string) => fireEvent.click(screen.getByTestId(`member-menu-${id}`));

  it("加人：填名字＋选岗位 ⇒ 调 `onAddMember(名字, 岗位)`", async () => {
    const onAddMember = vi.fn(async () => ({ ok: true }));
    show({ onAddMember });
    fireEvent.click(screen.getByTestId("member-add-open"));
    fireEvent.change(screen.getByTestId("member-add-name"), { target: { value: "小张" } });
    fireEvent.change(screen.getByTestId("member-add-role"), { target: { value: "designer" } });
    fireEvent.click(screen.getByTestId("member-add-submit"));
    await waitFor(() => expect(onAddMember).toHaveBeenCalledWith("小张", "designer"));
  });

  it("改名＝部分更新：只把名字交出去", async () => {
    const onRenameMember = vi.fn(async () => ({ ok: true }));
    show({ onRenameMember });
    openRowMenu("a2");
    fireEvent.click(screen.getByTestId("member-rename-a2"));
    fireEvent.change(screen.getByTestId("member-rename-input-a2"), { target: { value: "王师傅" } });
    fireEvent.click(screen.getByTestId("member-rename-save-a2"));
    await waitFor(() => expect(onRenameMember).toHaveBeenCalledWith("a2", "王师傅"));
  });

  it("删除要**二次确认**：先点删除**不调**；点了确认才调", async () => {
    const onRemoveMember = vi.fn(async () => ({ ok: true }));
    show({ onRemoveMember });
    openRowMenu("a2");
    fireEvent.click(screen.getByTestId("member-remove-a2"));
    expect(onRemoveMember).not.toHaveBeenCalled();           // 第一次点只是问
    fireEvent.click(screen.getByTestId("member-remove-confirm-a2"));
    await waitFor(() => expect(onRemoveMember).toHaveBeenCalledWith("a2"));
  });

  it("**D-16**：被拒（例如有活在跑）⇒ 后端那句原因**显示在屏上**，人还在名单里", async () => {
    const reason = "小王 手上有 1 件活正在跑——先等它跑完或先停止它，再移出项目";
    show({ onRemoveMember: async () => ({ ok: false, error: reason }) });
    openRowMenu("a2");
    fireEvent.click(screen.getByTestId("member-remove-a2"));
    fireEvent.click(screen.getByTestId("member-remove-confirm-a2"));
    const alert = await screen.findByTestId("member-write-error");
    expect(alert.textContent).toBe(reason);
    expect(alert.getAttribute("role")).toBe("alert");
    // **第 17 回合**：同一个错误位服务三个动作 ⇒ 挂上"**是哪个动作失败的**"（程序可读）。
    expect(alert.getAttribute("data-member-action")).toBe("remove");
    expect(screen.getByTestId("panel-member-row-a2")).toBeTruthy();   // 没被移出
  });

  it("**第 17 回合**：加人缺岗位被拒 ⇒ 错误位挂 `data-member-action=add`（与删人那条分得清）", async () => {
    show({ onAddMember: async () => ({ ok: false, error: "岗位不存在: 空岗位（先 plan_roles 或让负责人定岗位）" }) });
    fireEvent.click(screen.getByTestId("member-add-open"));
    fireEvent.change(screen.getByTestId("member-add-name"), { target: { value: "验收-小王" } });
    fireEvent.click(screen.getByTestId("member-add-submit"));
    const alert = await screen.findByTestId("member-write-error");
    expect(alert.getAttribute("data-member-action")).toBe("add");
    expect(alert.textContent).toContain("岗位不存在");
  });
});

// **第 17 回合（2026-09-27）**：窗内实测（run84）——负责人面板每行的「重命名」「删除」在 AX 里
// **不带成员身份**（无障碍名只有"重命名"/"删除"）⇒ 按名字定位极易落错行，V 就因为这两颗同名按钮
// **把另一位成员一起误改了**。判据：**两行的行内控件必须能唯一定位**（无障碍名带这一行是谁）。
// 可见文案与布局**一字不动**（`aria-label` 只影响无障碍名，不改 `textContent`）。
describe("第 17 回合：负责人面板行内控件的**可辨识无障碍名**（防再次误改）", () => {
  const twoRows = {
    project: { tasks: [], artifacts: [], roles: [{ id: "writer", title: "撰写" }] },
    members: [
      { id: "a1", name: "负责人", role: "coordinator", kind: "coordinator", role_title: "项目负责人" },
      { id: "a2", name: "小王", role: "writer", kind: "specialist", role_title: "撰写" },
      { id: "a3", name: "小李", role: "writer", kind: "specialist", role_title: "撰写" },
    ],
  };
  const showTwo = (extra: Record<string, unknown> = {}) =>
    render(<EmployeePanel detail={twoRows as never} subject="coordinator" memberId="a1"
                          onOpenFace={() => {}} onOpenTask={() => {}} {...extra} />);
  /** **F-17**：行内动作收进 hover 才出的 ⋮（右键同一个菜单）⇒ 先开菜单再点项。 */
  const openRowMenu = (id: string) => fireEvent.click(screen.getByTestId(`member-menu-${id}`));

  it("**F-17 之后**：菜单**每次只开一行** ⇒ 两条路都只能落到那一行（无障碍名仍带这一行是谁）", () => {
    showTwo({ onRenameMember: async () => ({ ok: true }), onRemoveMember: async () => ({ ok: true }) });
    // 开小王那一行的菜单 ⇒ 屏上**只有**他那一行的两个动作（**点不到别人的**——这比"同名不同名"更强）
    openRowMenu("a2");
    const renameOf = (who: string) => screen.getByRole("menuitem", { name: named("shell.rename", who) });
    const deleteOf = (who: string) => screen.getByRole("menuitem", { name: named("common.delete", who) });
    expect(renameOf("小王").getAttribute("aria-label")).toBe(named("shell.rename", "小王"));
    expect(screen.queryByTestId("member-remove-a3")).toBeNull();     // 小李那一行的动作**不在 DOM 里**
    expect(deleteOf("小王").textContent).toBe(i18n.t("common.delete"));  // 可见文案一字不动
    cleanup();
    // 换开小李那一行 ⇒ 名字换成他（**能唯一定位**，且同时只存在一份）
    showTwo({ onRenameMember: async () => ({ ok: true }), onRemoveMember: async () => ({ ok: true }) });
    openRowMenu("a3");
    expect(deleteOf("小李").getAttribute("aria-label")).toBe(named("common.delete", "小李"));
    expect(screen.queryByTestId("member-remove-a2")).toBeNull();
  });

  it("按名字点第二行那颗 ⇒ **只**动第二行（第一行不进二次确认）——这就是误改的防线", () => {
    showTwo({ onRenameMember: async () => ({ ok: true }), onRemoveMember: async () => ({ ok: true }) });
    openRowMenu("a3");
    fireEvent.click(screen.getByRole("menuitem", { name: named("common.delete", "小李") }));
    expect(screen.getByTestId("member-remove-confirm-a3")).toBeTruthy();
    expect(screen.queryByTestId("member-remove-confirm-a2")).toBeNull();
    // **F-17 之后**：菜单每次只开一行 ⇒ 关掉小李那一行、再开小王那一行，点「重命名」
    // 只开**他那一行**的输入框（初始值＝那一行的人名）；小李那一行不会被碰。
    fireEvent.click(screen.getByTestId("member-menu-a3"));          // 关掉小李的菜单（再点那颗 ⋮）
    openRowMenu("a2");
    fireEvent.click(screen.getByRole("menuitem", { name: named("shell.rename", "小王") }));
    expect((screen.getByTestId("member-rename-input-a2") as HTMLInputElement).value).toBe("小王");
    expect(screen.queryByTestId("member-rename-input-a3")).toBeNull();
  });

  it("**B③（组件层）**：删除要二次确认、调的就是软删那条、且**删后归属写在屏上**", async () => {
    const onRemoveMember = vi.fn(async () => ({
      ok: true, agent: { id: "a2", name: "小王" }, unassigned_tasks: [{ id: "t1", title: "第 1 讲讲稿" }],
    }));
    showTwo({ onRemoveMember });
    openRowMenu("a2");
    fireEvent.click(screen.getByRole("menuitem", { name: named("common.delete", "小王") }));
    expect(onRemoveMember).not.toHaveBeenCalled();                 // 第一次只是问（二次确认）
    fireEvent.click(screen.getByTestId("member-remove-confirm-a2"));
    await waitFor(() => expect(onRemoveMember).toHaveBeenCalledWith("a2"));
    // **归属那句**（第 18 回合）：零新词条——既有 `projectDetail.unassigned` ＋ 既有
    // `projects.statusEnded` ＋ 后端给的任务名；连"是谁的活"一起写出来。
    const line = await screen.findByTestId("member-removed-unassigned");
    expect(line.textContent).toBe(
      `${i18n.t("projectDetail.unassigned")}：第 1 讲讲稿（小王${i18n.t("projects.statusEnded")}）`);
    // 程序可读锚点（第 17 回合那份）仍在，窗与单测都可以直接读。
    const card = screen.getByTestId("employee-panel-card-members");
    expect(card.getAttribute("data-remove-unassigned-count")).toBe("1");
    expect(card.getAttribute("data-remove-unassigned")).toBe("第 1 讲讲稿");
  });

  it("**B③（负向）**：名下**没有**未完成的活 ⇒ **不写**归属那句（不编、不留空壳）", async () => {
    const onRemoveMember = vi.fn(async () => ({ ok: true, agent: { id: "a2", name: "小王" }, unassigned_tasks: [] }));
    showTwo({ onRemoveMember });
    openRowMenu("a2");
    fireEvent.click(screen.getByRole("menuitem", { name: named("common.delete", "小王") }));
    fireEvent.click(screen.getByTestId("member-remove-confirm-a2"));
    await waitFor(() => expect(onRemoveMember).toHaveBeenCalledWith("a2"));
    expect(screen.queryByTestId("member-removed-unassigned")).toBeNull();
    const card = screen.getByTestId("employee-panel-card-members");
    expect(card.getAttribute("data-remove-unassigned-count")).toBe("0");
  });
});

describe("W4 产物数字位（可见；0 也写 0）", () => {
  it("选中的人有产物 ⇒ 数字位＝载荷里的数；0 ⇒ 写 0", () => {
    const shape = (n: number) => ({
      project: { tasks: [], artifacts: [] },
      members: [{ id: "a2", name: "课程设计师", role: "designer", kind: "specialist", role_title: "课程设计", artifacts: n }],
    });
    render(<EmployeePanel detail={shape(3) as never} subject="employee" memberId="a2"
                          onOpenFace={() => {}} onOpenTask={() => {}} />);
    expect(screen.getByTestId("rail-door-artifacts-count").textContent).toBe("3");
    cleanup();
    render(<EmployeePanel detail={shape(0) as never} subject="employee" memberId="a2"
                          onOpenFace={() => {}} onOpenTask={() => {}} />);
    expect(screen.getByTestId("rail-door-artifacts-count").textContent).toBe("0");
  });
});

// **Owner 2026-09-27（F-13／F-14／F-15）**：**面板成员行**也走同一条显示规则——
// 角色词只认 `roles[].title`（载荷 `role_title`）；**名字===角色 ⇒ 只显示名字**（那一格空着）。
describe("F-13／F-14／F-15：面板成员行的名字与角色", () => {
  const panel = (members: { id: string; name: string; role_title: string }[]) =>
    render(<EmployeePanel detail={{ project: { tasks: [], artifacts: [], roles: [] }, members } as never}
                          subject="coordinator" memberId="a1" onOpenFace={() => {}} onOpenTask={() => {}} />);

  it("名字≠角色 ⇒ `名字 · 角色`（角色在灰字那一格）", () => {
    panel([{ id: "a1", name: "负责人", role_title: "项目负责人" }, { id: "a2", name: "小王", role_title: "撰写" }]);
    const row = screen.getByTestId("panel-member-row-a2").textContent || "";
    expect(row).toContain("小王");
    expect(row).toContain("· 撰写");
  });

  it("名字===角色 ⇒ **只显示名字**（不重复）", () => {
    panel([{ id: "a1", name: "负责人", role_title: "项目负责人" }, { id: "a2", name: "撰写", role_title: "撰写" }]);
    const row = screen.getByTestId("panel-member-row-a2").textContent || "";
    expect(row).toContain("撰写");
    expect(row).not.toContain("· 撰写");        // 没有第二遍
  });
});

// Employee progress follows the same current assignments as their task list.
describe("员工本人进度", () => {
  const project = {
    project: { tasks: [
      { id: "t1", title: "课程一", status: "running", assignee: "a2" },
      { id: "t2", title: "课程二", status: "reported", assignee: "a2" },
      { id: "t3", title: "课程三", status: "queued", assignee: "a2" },
      { id: "other", title: "别人的任务", status: "running", assignee: "a3" },
    ], artifacts: [] },
    members: [{ id: "a2", name: "小王", role: "writer", kind: "specialist", role_title: "撰写", artifacts: 1 }],
  };
  const show = () => render(<EmployeePanel detail={project as never} subject="employee" memberId="a2"
                                           onOpenFace={() => {}} onOpenTask={() => {}} />);

  it("排除其他员工任务，进度与本人当前分工一致", () => {
    show();
    const card = screen.getByTestId("employee-panel-card-progress");
    expect(card.querySelector(".rail-card-title")!.textContent).toBe(i18n.t("rail.progress"));
    expect(screen.getByTestId("employee-panel-project-progress").textContent)
      .toBe(i18n.t("projects.boardSummary", { total: 3, running: 1, awaiting: 1, queued: 1 }));
  });

  it("**负向**：它**不**把「本轮」那份计划再写一遍（那是内容区那一行的家）", () => {
    show();
    const text = screen.getByTestId("employee-panel-project-progress").textContent || "";
    expect(text).not.toContain(i18n.t("progress.plan", { done: 0, total: 3 }).replace("0/3", ""));
    expect(text).not.toMatch(/计划/);                    // 项目级这一格不出现"计划 d/t"那一句
  });
});

// **F-17／F-18（Owner 2026-09-27）**：**列表行规范**——行内**只留 1 个常显动作**（点这一行＝打开他那一面）；
// **改名／删除收进 hover 才出的 ⋮**；**右键打开的是同一个菜单**（全仓原来 `onContextMenu` ＝ 0 ⇒ 这是第一处，
// 但**不是第二套菜单**）；**键盘可达路径不许退化**；另配一张 hover 简介卡。
describe("F-17／F-18：面板员工行的列表行规范", () => {
  const team = {
    project: { tasks: [{ id: "t1", title: "课程一", status: "queued", assignee: "a2" }], artifacts: [], roles: [] },
    members: [
      { id: "a1", name: "负责人", role: "coordinator", kind: "coordinator", role_title: "项目负责人" },
      { id: "a2", name: "小王", role: "writer", kind: "specialist", role_title: "撰写", progress: { done: 0, total: 1 } },
    ],
  };
  const show = () => render(<EmployeePanel detail={team as never} subject="coordinator" memberId="a1"
                                          onOpenFace={() => {}} onOpenTask={() => {}} onOpenMember={() => {}} />);

  it("**负向①**：没开菜单 ⇒ 屏上**不得**出现「重命名／删除」（常显动作只剩「点这一行」）", () => {
    show();
    expect(screen.queryByTestId("member-rename-a2")).toBeNull();
    expect(screen.queryByTestId("member-remove-a2")).toBeNull();
    expect(screen.queryByTestId("member-menu-panel-a2")).toBeNull();
    // 常显的那一个动作＝点这一行（打开他的人那一面）——它还在。
    expect(screen.getByTestId("panel-member-a2")).toBeTruthy();
  });

  it("**负向②**：**右键 ＝ 同一个菜单**（同一份状态；屏上不许出现两套菜单）", () => {
    show();
    fireEvent.contextMenu(screen.getByTestId("panel-member-row-a2"));
    expect(screen.getAllByTestId(/^member-menu-panel-/)).toHaveLength(1);   // **只有一份**
    expect(screen.getByTestId("member-menu-panel-a2")).toBeTruthy();        // 与 ⋮ 打开的是同一个
    fireEvent.click(screen.getByRole("menuitem", { name: named("common.delete", "小王") }));
    expect(screen.getByTestId("member-remove-confirm-a2")).toBeTruthy();    // 右键开出来的菜单项同样可用
  });

  it("**负向③**：键盘可达路径**不许退化**（⋮ 是能 Tab 到的真按钮；菜单项也是真按钮）", () => {
    show();
    const kebab = screen.getByTestId("member-menu-a2");
    expect(kebab.tagName).toBe("BUTTON");                      // Tab 能到
    expect(kebab.getAttribute("aria-haspopup")).toBe("menu");
    expect(kebab.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(kebab);                                    // Enter/Space 走的就是这一跳
    expect(screen.getByTestId("member-menu-a2").getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("menuitem", { name: named("shell.rename", "小王") }).tagName).toBe("BUTTON");
  });

  it("hover 简介卡：名字 · 角色 ＋ 职责 ＋ 他手上几件活（只读、取既有词条、**无机器词**）", () => {
    show();
    const card = screen.getByTestId("member-card-a2");
    expect(card.textContent).toContain("小王 · 撰写");
    expect(card.textContent).toContain(i18n.t("employeeView.dutyMember"));
    expect(card.textContent).toContain(`${i18n.t("employeeView.whatHeHolds")}：1`);
    for (const machine of ["unknown", "_id", "{", "}"]) expect(card.textContent).not.toContain(machine);
  });
});

// **F-11（Owner 2026-09-27）· 中断原因入口**：`已中断` 旁边给一个**默认收起**的「执行记录」折叠
// （标题复用既有词条 `projectDetail.attempts`）；**人话原因**与**机器词**都只在折叠里。
// 原因来源＝`service.py:1823` 写进 `runs[-1].reason`（客户端 `api.ts` 已类型化）。
describe("F-11：中断的活有原因入口（默认收起；机器词只在折叠里）", () => {
  const REASON = "上一执行者已退出，结果可能未知；请检查后确认重新执行";
  const shape = (status: string, runs: unknown[]) => ({
    project: { tasks: [{ id: "t1", title: "讲稿", status, assignee: "a2", role_id: "script",
                         criteria: [], instructions: "", runs }],
               artifacts: [] },
    members: [{ id: "a2", name: "小王", role: "writer", kind: "specialist", role_title: "撰写" }],
  });
  const show = (detail: unknown) => render(<EmployeePanel detail={detail as never} subject="employee" memberId="a2"
                                                          onOpenFace={() => {}} onOpenTask={() => {}} />);

  it("中断的活 ⇒ 「执行记录」折叠在、**默认收起**；点开才看到原因（人话）", () => {
    show(shape("interrupted", [{ status: "interrupted", reason: REASON, session_id: "p1#a2#t1#abcdef123456" }]));
    const fold = screen.getByTestId("task-reason-t1");
    expect(fold.tagName).toBe("DETAILS");
    expect((fold as HTMLDetailsElement).open).toBe(false);              // **默认收起**
    expect(fold.querySelector("summary")!.textContent).toBe(i18n.t("projectDetail.attempts"));
    expect(screen.getByTestId("task-reason-text-t1").textContent).toBe(REASON);
    fireEvent.click(fold.querySelector("summary")!);
    expect((fold as HTMLDetailsElement).open).toBe(true);
  });

  it("**负向①**：机器词（`*_id`／`status`）**只在这个折叠里**——折叠之外那一行只有「已中断」", () => {
    show(shape("interrupted", [{ status: "interrupted", reason: REASON, session_id: "p1#a2#t1#abcdef123456" }]));
    const row = screen.getByTestId("own-task-wrap-t1");
    const visible = row.cloneNode(true) as HTMLElement;
    visible.querySelector("details")!.remove();                          // 折叠收着 ⇒ 它里面的字看不见
    const visibleText = visible.textContent || "";
    expect(visibleText).toContain(i18n.t("projectNav.interrupted"));
    expect(visibleText).not.toContain("session_id");                     // 机器词不许露在外面
    expect(visibleText).not.toContain("abcdef123456");
    expect(visibleText).not.toContain(REASON);                           // 人话原因也在折叠里
    expect(screen.getByTestId("task-reason-machine-t1").textContent).toContain("abcdef123456");
  });

  it("**负向②**：没中断的活**没有**这个折叠（不摆空壳）", () => {
    show(shape("running", [{ status: "running", session_id: "s" }]));
    expect(screen.queryByTestId("task-reason-t1")).toBeNull();
  });
});

// **F-29（V run93，2026-09-27）**：**面板成员行**也必须只出**一个**分隔符（` · `，点前有空格）。
// 改前这里拼的是 `· 角色` ⇒ 与左栏那处的 `名字 · 角色` 不一致（V 逐字：`验收-小王 · · 课程设计师`）。
describe("F-29：面板成员行的分隔符（一处来源）", () => {
  const show = () => render(<EmployeePanel detail={{ project: { tasks: [], artifacts: [], roles: [] }, members: [
    { id: "a1", name: "负责人", role: "coordinator", kind: "coordinator", role_title: "项目负责人" },
    { id: "a2", name: "验收-小王", role: "course-designer", kind: "specialist", role_title: "课程设计师" },
  ] } as never} subject="coordinator" memberId="a1" onOpenFace={() => {}} onOpenTask={() => {}} />);

  it("`验收-小王 · 课程设计师`：**只有一个点**、**点前有空格**；同级 role 那一格＝` · 课程设计师`", () => {
    show();
    const row = screen.getByTestId("panel-member-row-a2");
    const text = row.textContent || "";
    expect(text.startsWith("验收-小王 · 课程设计师")).toBe(true);
    expect(text).not.toContain("· ·");
    expect(text).not.toMatch(/\S·/);
    expect(row.querySelector(".rail-task-status")!.textContent).toBe(" · 课程设计师");
  });

  it("**上屏负向**：整屏正文里不许出现 `· ·`，也不许出现「点前没空格」的字面", () => {
    show();
    const body = document.body.textContent || "";
    expect(body).not.toContain("· ·");
    expect(body).not.toContain("小王·");
    expect(body).not.toContain("课程设计师·");
  });
});

// **V run95（2026-09-27）· 看板在运行面可达**：负责人面上必须有**能打开看板的那一格**，
// 而且**卡片主题与看板分支的主题一致**（改前：卡只给员工、分支只给负责人 ⇒ 屏上永远点不到）。
describe("V run95：负责人面上看板可达（不是只给门 testid）", () => {
  const team = {
    project: { tasks: [{ id: "t1", title: "课程一", status: "running", assignee: "a2" },
                       { id: "t2", title: "课程二", status: "queued", assignee: "a2" }], artifacts: [] },
    members: [{ id: "a1", name: "负责人", role: "coordinator", kind: "coordinator", role_title: "项目负责人" },
              { id: "a2", name: "小王", role: "writer", kind: "specialist", role_title: "撰写" }],
  };
  const show = () => render(<EmployeePanel detail={team as never} subject="coordinator" memberId="a1"
                                          onOpenFace={() => {}} onOpenTask={() => {}} />);

  it("负责人面：「任务」卡在，而且里面就是**看板**（点一行能开那件活）", () => {
    show();
    const card = screen.getByTestId("employee-panel-card-tasks");
    expect(within(card).getByTestId("project-board")).toBeTruthy();     // 看板就在这张卡里
    expect(within(card).getByTestId("board-summary")).toBeTruthy();
    fireEvent.click(within(card).getByTestId("board-row-t1"));          // 运行面真的点得到
    expect(screen.getByTestId("employee-panel-card-tasks")).toBeTruthy();
  });
});

// **W25 员工级徽标（Owner 16:3x 已批形状 · 2026-09-27 第 69 回合）**：**员工面板**这一处——
// 读的就是这个人在本项目的 `assignment.status`（`person.status`）。同一个词条
// （`projects.statePaused`）与项目带上那一枚**同一个说法**；暂停**不是**崩溃、**不是**归档。
describe("W25 员工级：这一行的人在本项目已暂停 ⇒ 「已暂停」徽标（只给那一个人）", () => {
  const team = {
    project: { tasks: [], artifacts: [], roles: [] },
    members: [
      { id: "a1", name: "负责人", role: "coordinator", kind: "coordinator", role_title: "项目负责人" },
      { id: "a2", name: "小王", role: "writer", kind: "specialist", role_title: "撰写", status: "paused" },
      { id: "a3", name: "小李", role: "writer", kind: "specialist", role_title: "撰写", status: "active" },
    ],
  };
  const show = () => render(<EmployeePanel detail={team as never} subject="coordinator" memberId="a1"
                                          onOpenFace={() => {}} onOpenTask={() => {}} />);

  it("暂停的那个人有徽标、别人没有；这一屏没有错误态、也没有「已归档」", () => {
    show();
    expect(screen.getByTestId("panel-member-paused-badge-a2").textContent).toBe("已暂停");
    expect(screen.queryByTestId("panel-member-paused-badge-a3")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();                     // 暂停 ≠ 崩溃
    expect(screen.queryByText(i18n.t("projects.archivedTag"))).toBeNull();  // 暂停 ≠ 归档
  });
});


it("the lead shows one project summary and the project's registered count, even with no personal artifacts", () => {
  const detail = {project:{coordinator_agent_id:"lead",tasks:[{id:"task",title:"A long task",status:"reported",assignee:"editor"}],artifacts:[{task_id:"task"}]},
    members:[{id:"lead",name:"Lead",artifacts:0},{id:"editor",name:"Editor",artifacts:1}]};
  render(<EmployeePanel detail={detail} subject="coordinator" memberId="lead" onOpenFace={() => {}} onOpenTask={() => {}} />);
  expect(screen.getByTestId("board-summary")).toBeTruthy();
  expect(screen.queryByTestId("employee-panel-card-progress")).toBeNull();
  expect(screen.getByTestId("rail-door-artifacts-count").textContent).toBe("1");
});

it("the lead's summary opens the exact requested drafts and counts reported tasks separately", () => {
  const onOpenTask=vi.fn();
  const author="李岚";
  const ownerDeliveries=([1,2] as const).map(index=>({
    task_id:`task-${index}`,task_title:"修改同一稿",attempt:`p1#editor#task-${index}#run`,attempt_number:1,
    artifact_id:`artifact-${index}`,artifact_sha256:String(index).repeat(64),report_sha256:"c".repeat(64),
    name:"reading-brief-v2.md",revision_number:index,delivered_at:1,author_id:"editor",author_name:author,
    status:"pending" as const,decision:null,review_token:"d".repeat(64),
    review:index===1?{status:"not_reviewed" as const}:{status:"unverified" as const,reviewer_name:"陈实"},
  }));
  const detail={assistant_managed:false,owner_deliveries:ownerDeliveries,project:{tasks:[
    {id:"task-1",title:"修改同一稿",status:"reported"},{id:"task-2",title:"修改同一稿",status:"reported"},
    {id:"review",title:"验证稿件",status:"reported"},
  ]}};
  render(<EmployeePanel detail={detail} subject="coordinator" onOpenFace={()=>{}} onOpenTask={onOpenTask}/>);
  expect(screen.getByText(/3 已汇报/,{selector:".rail-card > p"})).toBeTruthy();
  expect(screen.queryByText(/3 待你验收/)).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:/reading-brief-v2.md.*修改稿 2.*李岚.*陈实.*验证不足/}));
  expect(onOpenTask).toHaveBeenCalledWith("task-2");
});

describe("current-conversation responses keep their actual scope and destination", () => {
  const responseDetail = {
    project:{id:"p",tasks:Array.from({length:6},(_,index)=>({id:`task-${index}`,title:`Task ${index}`,status:"reported",assignee:"a2"})),artifacts:[]},
    members:[{id:"a2",name:"小林",role:"editor",status:"active"}],
    needs_you:[{kind:"task",id:"task-0",text:"A different execution needs a decision"}],
  };
  it.each([
    {language:"zh",title:"当前交流待回应",hint:"当前交流有 2 条待回应。任务执行中的事项请查看对应工作记录或收件箱。"},
    {language:"en",title:"Needs you in this conversation",hint:"2 pending in this conversation. Task execution requests remain in their work records or Inbox."},
  ])("labels the provided conversation count accurately in $language", async ({language,title,hint}) => {
    const previous=i18n.language;
    try {
      await i18n.changeLanguage(language);
      render(<EmployeePanel detail={responseDetail} subject="employee" memberId="a2" awaitingCount={2}
        onOpenResponses={()=>{}} onOpenFace={()=>{}} onOpenTask={()=>{}}/>);
      const card=screen.getByTestId("employee-panel-card-awaiting");
      expect(within(card).getByRole("heading",{name:title}).textContent).toBe(title);
      expect(within(card).getByTestId("rail-card-empty-awaiting").textContent).toBe(hint);
      expect(within(card).getAllByRole("button")).toHaveLength(1);
    } finally {cleanup();await i18n.changeLanguage(previous);}
  });

  it("opens the central responses callback without navigating to a task or the right viewer", () => {
    const onOpenResponses=vi.fn(),onOpenFace=vi.fn(),onOpenTask=vi.fn();
    render(<EmployeePanel detail={responseDetail} subject="employee" memberId="a2" awaitingCount={2}
      onOpenResponses={onOpenResponses} onOpenFace={onOpenFace} onOpenTask={onOpenTask}/>);
    fireEvent.click(screen.getByTestId("employee-panel-open-responses"));
    expect(onOpenResponses).toHaveBeenCalledTimes(1);
    expect(onOpenResponses).toHaveBeenCalledWith();
    expect(onOpenFace).not.toHaveBeenCalled();
    expect(onOpenTask).not.toHaveBeenCalled();
  });

  it("does not turn project requests into a conversation count or show an action without a target", () => {
    const onOpenResponses=vi.fn();
    const view=render(<EmployeePanel detail={responseDetail} subject="employee" memberId="a2" awaitingCount={0}
      onOpenResponses={onOpenResponses} onOpenFace={()=>{}} onOpenTask={()=>{}}/>);
    expect(screen.queryByTestId("employee-panel-card-awaiting")).toBeNull();
    expect(screen.queryByTestId("employee-panel-open-responses")).toBeNull();
    view.rerender(<EmployeePanel detail={responseDetail} subject="employee" memberId="a2" awaitingCount={5}
      onOpenFace={()=>{}} onOpenTask={()=>{}}/>);
    expect(screen.getByTestId("rail-card-empty-awaiting").textContent).toContain("5");
    expect(screen.queryByTestId("employee-panel-open-responses")).toBeNull();
    expect(onOpenResponses).not.toHaveBeenCalled();
  });
});
