// B3 —— 左栏的唯一一份推导（projectView.deriveRailView）。
//
// 这一层测的是**两个视图同源**那条判据的根：团队聚合行必须能从**同一份载荷**的成员行算出来。
// 它不替代界面测试（ProjectsRail.test.tsx），而是让"同源"在数据层就有一个可判定的形状：
// 把成员行按 (任期, 标签) 数一遍，必须逐格等于服务端给的聚合行——**既不多算也不漏算**。

import { describe, expect, it } from "vitest";
import { deriveRailView, memberDisplayTextOf, memberLabelOf, memberRoleSuffixOf } from "./projectView";
import type { ProjectOverview, ProjectRow } from "./api";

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

const project = (over: Partial<ProjectRow> = {}): ProjectRow => ({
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
  members: [member(), member({ id: "j-b", name: "讲稿员B" })],
  archived_members: [],
  tasks: { queued: 0, running: 0, reported: 1, accepted: 1, rejected: 0 },
  artifacts: 3,
  needs_you: [],
  ...over,
});

const overview = (over: Partial<ProjectOverview> = {}): ProjectOverview => ({
  ok: true,
  readonly: true,
  include_archived: true,
  team_key: "domain",
  projects: [project()],
  residents: [],
  team: [{ key: "project:课程讲稿", tenure: "project", label: "课程讲稿", count: 2, archived: 0, domains: ["课程讲稿"], projects: ["pf17a9fa0df44"] }],
  needs_you_total: 0,
  ...over,
});

describe("deriveRailView — 一次载荷，两个视图", () => {
  it("团队聚合行 = 同一份载荷里成员行按 (任期, 标签) 数一遍", () => {
    const view = deriveRailView(overview());
    const rows = view.projects.flatMap((p) => [...p.members, ...p.archivedMembers]);
    const expected = new Map<string, { tenure: string; label: string; count: number }>();
    for (const m of rows) {
      const label = m.domain || m.roleId || m.name;
      const key = `${m.tenure}:${label}`;
      const cur = expected.get(key) ?? { tenure: m.tenure, label, count: 0 };
      cur.count += 1;
      expected.set(key, cur);
    }
    expect(view.teamRows.map((r) => ({ tenure: r.tenure, label: r.label, count: r.count }))).toEqual(
      [...expected.values()],
    );
    // 同类聚合成**一行**，不是两行。
    expect(view.teamRows.filter((r) => r.label === "课程讲稿")).toHaveLength(1);
    expect(view.teamRows[0].count).toBe(2);
  });

  it("常驻员工的分身归常驻员工：不算项目员工，但算它的在岗数", () => {
    const view = deriveRailView(
      overview({
        projects: [
          project({
            members: [
              member({ id: "j-inst", name: "设计", role: "design", role_title: "平面设计", domain: "平面设计", resident_ref: "r-design-lead" }),
              member({ id: "j-own", name: "设计B", role: "design", role_title: "平面设计", domain: "平面设计" }),
            ],
          }),
        ],
        residents: [
          { id: "r-design-lead", name: "设计负责人", role: "design", domain: "平面设计", archived: false, instances: 1, projects: ["pf17a9fa0df44"] },
        ],
        team: [{ key: "project:平面设计", tenure: "project", label: "平面设计", count: 1, archived: 0, domains: ["平面设计"], projects: ["pf17a9fa0df44"] }],
      }),
    );
    const members = view.projects[0].members;
    expect(members.find((m) => m.id === "j-inst")?.isResidentInstance).toBe(true);
    expect(members.find((m) => m.id === "j-own")?.isResidentInstance).toBe(false);
    // 两个成员行都标着「项目员工」以外的任期，但团队视图只把**真项目员工**算进去（1，不是 2）。
    expect(view.teamRows[0].count).toBe(1);
    expect(view.residents[0].instances).toBe(1);
  });

  it("项目的进度与产物数直接来自服务端，不在这里重算", () => {
    const view = deriveRailView(overview());
    expect(view.projects[0].tasksAccepted).toBe(1);
    expect(view.projects[0].tasksTotal).toBe(2); // reported 1 + accepted 1
    expect(view.projects[0].artifacts).toBe(3);
  });

  it("归档项目保留在视图里（归档不删），由界面决定默认隐藏", () => {
    const view = deriveRailView(
      overview({ projects: [project({ status: "archived", archived_at: 99 })] }),
    );
    expect(view.projects[0].archived).toBe(true);
  });

  it("空的载荷 = 真的没有项目/队员，不是错误", () => {
    const view = deriveRailView(overview({ projects: [], team: [], residents: [], needs_you_total: 0 }));
    expect(view).toEqual({ projects: [], teamRows: [], residents: [], needsYouTotal: 0 });
  });

  it("中断任务：具名任务 + 原因 + 尝试次数 + 最后一次尝试保留的产物（同一份后端载荷）", () => {
    const view = deriveRailView(
      overview({
        projects: [
          project({
            tasks: { queued: 0, running: 0, interrupted: 2, reported: 1, accepted: 1, rejected: 0 },
            interrupted_tasks: [
              {
                id: "t-i1",
                project_id: "pf17a9fa0df44",
                title: "第 1 讲讲稿",
                assignee: "j-script",
                status: "interrupted",
                runs: [
                  { session_id: "s1", status: "interrupted", started_at: 1, ended_at: 2, reason: "模型不可用", artifact: "/tmp/course/.project-artifacts/pf17a9fa0df44/t-i1-v1.md" },
                  { session_id: "s2", status: "interrupted", started_at: 3, ended_at: 4, reason: "执行进程已退出" },
                ],
              },
              {
                id: "t-i2",
                title: "第 2 讲讲稿",
                status: "interrupted",
                report: { summary: "执行失败", detail: "汇报失败", artifacts: [], at: 5 },
                runs: [],
              },
            ],
          }),
        ],
      }),
    );
    const [a, b] = view.projects[0].interruptedTasks;
    // 具名任务 + 尝试数 = 服务端 runs 审计条数（attempt 只由后端记账）。
    // run1 写好了产物、run2 才中断：产物必须回溯到 run1，不能因为最后一条没有
    // artifact 就把已登记文件藏起来；来源尝试号显式给出，不冒称最新尝试产出。
    expect(a).toEqual({
      id: "t-i1",
      title: "第 1 讲讲稿",
      reason: "执行进程已退出",
      attempts: 2,
      assignee: "j-script",
      lastAttemptSession: "s2",
      artifact: "/tmp/course/.project-artifacts/pf17a9fa0df44/t-i1-v1.md",
      artifactAttempt: 1,
      artifactSession: "s1",
    });
    // 没有 runs 时：原因退回 report.detail，产物不猜。
    expect(b).toEqual({ id: "t-i2", title: "第 2 讲讲稿", reason: "汇报失败", attempts: 0, assignee: "", lastAttemptSession: "", artifact: undefined, artifactAttempt: 0, artifactSession: undefined });
  });

  it("没有中断任务的项目不投影出中断块", () => {
    const view = deriveRailView(overview());
    expect(view.projects[0].interruptedTasks).toEqual([]);
  });
});

// **Owner 2026-09-27（F-13／F-14／F-15）**：**角色词只认 `roles[].title`**（载荷 `role_title`），
// **名字与角色逐字相同 ⇒ 只显示名字**，否则 `名字 · 角色`。这一条规则只有**一处**（`memberLabelOf`），
// 面板成员行／左栏项目员工行／左栏「我的团队」／看板行都读它。
describe("F-13／F-14／F-15：成员这一行怎么念（一处规则）", () => {
  it("名字===角色 ⇒ 只显示名字（不把同一件事说两遍）；否则 名字 · 角色", () => {
    expect(memberLabelOf("课程设计师", "课程设计师")).toEqual({ name: "课程设计师", role: "" });
    expect(memberLabelOf("小王", "撰写")).toEqual({ name: "小王", role: "撰写" });
    expect(memberLabelOf("小王", "")).toEqual({ name: "小王", role: "" });        // 没有角色词 ⇒ 只有名字
    expect(memberLabelOf("", "撰写")).toEqual({ name: "", role: "撰写" });        // 名字空 ⇒ 仍不编名字
  });

  it("角色词**只认 `role_title`**：`role` 是 slug ⇒ **不许**兜底露到界面上", () => {
    const view = deriveRailView(overview({ projects: [project({ members: [
      member({ id: "j-slug", name: "小王", role: "course-designer", role_title: "" }),
    ] })] }));
    expect(view.projects[0].members[0].roleLabel).toBe("");                      // 不是 "course-designer"
    expect(memberLabelOf("小王", view.projects[0].members[0].roleLabel).role).toBe("");
  });
});

// **F-29（V run93 在轻夹具上抓到，2026-09-27）**：**分隔符只有一处**——`名字 · 角色`（**一个空格-点-空格**）。
// 改前两处各拼各的：面板成员行拼成 `名字 · · 角色`（点两次）、左栏员工行拼成 `名字· 角色`（点前没空格）。
describe("F-29：名字与角色之间的分隔符只有一个来源", () => {
  it("`名字 · 角色`（空格-点-空格）；**名字===角色 ⇒ 没有点、没有后缀**", () => {
    expect(memberRoleSuffixOf("小王", "撰写")).toBe(" · 撰写");
    expect(memberDisplayTextOf("小王", "撰写")).toBe("小王 · 撰写");
    expect(memberRoleSuffixOf("撰写", "撰写")).toBe("");           // 同名 ⇒ 只显示名字
    expect(memberDisplayTextOf("撰写", "撰写")).toBe("撰写");
    expect(memberDisplayTextOf("小王", "")).toBe("小王");           // 没有角色词 ⇒ 只有名字
  });

  it("**负向**：不许出现 `· ·`、也不许出现「点前没空格」", () => {
    const text = memberDisplayTextOf("小王", "撰写");
    expect(text).not.toContain("· ·");
    expect(text).not.toMatch(/\S·/);                              // `小王· 撰写` 这种必红
    for (const [who, what] of [["验收-小王", "课程设计师"], ["小王", "撰写"], ["撰写", "撰写"]]) {
      const shown = memberDisplayTextOf(who, what);
      expect(shown).not.toContain("· ·");
      expect(shown).not.toMatch(/\S·/);
    }
  });
});
