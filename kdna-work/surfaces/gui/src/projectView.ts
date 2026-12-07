// B3 —— 左栏的**唯一一份推导**：一次载荷 → 两个视图。
//
// 需求（B3 §3）写得很硬：「按项目」与「我的团队」读同一份数据，**改一处数据 → 两处必须
// 同时变（只变一处即红）**。所以推导只有这一个函数：两个视图渲染的是同一个 `RailView`，
// 谁要是自己再算一遍（哪怕只是缓存一行数字），负向对照就会红。
//
// 这个文件只做**事实**（计数、id、状态取值），不做文案：界面上的词（常驻员工 / 项目员工 /
// 加入项目 / …）一律来自 i18n（R24），因为改称呼不该动协议，也不该动这一层。

import { useEffect, useState } from "react";
import {
  getProjects, WALL_CHANGED, PROJECTS_CHANGED, ASSISTANT_CONTEXT_CHANGED,
  type ProjectMemberRow,
  type ProjectOverview,
  type ProjectRow,
  type ResidentRow,
  type TeamRow,
} from "./api";

export interface RailMember {
  id: string;
  name: string;
  roleId: string;
  /** 岗位的人话标题，行上的**角色徽标**（B3 §1①）。 */
  roleLabel: string;
  kind: string;
  tenure: string;
  /** active / queued / ended */
  status: string;
  domain: string;
  archived: boolean;
  /** 常驻员工在项目里的分身——行上标"常驻员工"，但它不算项目员工。 */
  isResidentInstance: boolean;
  /** 进度：这个人已交的活 / 派给他的活（B3 §1③）。 */
  done: number;
  total: number;
  /** 产物数（B3 §1④）。 */
  artifacts: number;
  /** W2（2026-09-27）**只读指针**：这个人自己那条流的会话 id（没尝试 ⇒ 空串）。
   *  与 `task_items[].session_id` 同一条规则；只用于"点他＝进他的会话"。 */
  sessionId: string;
}

export interface RailProject {
  assistantManaged?: boolean;
  id: string;
  title: string;
  workspace: string;
  status: string;
  archived: boolean;
  pinned?: boolean;
  pinnedAt?: number;
  /** **W25（第 69 回合）**：项目级暂停的三件只读审计信息——**就是后端那份字段的投影**
   *  （第 68 件已进 `/v1/projects`），不是界面新造的第二份状态；没暂停时是空串／0／空串。 */
  pausedBy: string;
  pausedAt: number;
  pausedReason: string;
  /** 正在跑的活有几件（既有 `tasks.running` 计数的投影）：只用来决定「立即停」该不该出现。 */
  runningTasks: number;
  members: RailMember[];
  archivedMembers: RailMember[];
  artifacts: number;
  needsYou: number;
  /** 项目进度 = 已验收 / 全部任务（和成员行的"这个人的进度"是两个粒度，不混着说）。 */
  tasksAccepted: number;
  tasksTotal: number;
  coordinatorId: string;
  taskItems?: ProjectRow["task_items"];
  /** 排队中的项目任务（M1-3：桌面入口的执行对象；来自后端 projects 同一份 truth）。 */
  queuedTasks: { id: string; title: string; assignee: string }[];
  /** 中断中的任务（显式恢复入口）：具名任务、失败原因、尝试次数、保留产物。
   *
   * 产物回溯：中断可能发生在**写产物之后、登记之前**，也可能在更早的尝试——所以取
   * 最近一次**真实登记了 artifact** 的尝试（不冒称最新尝试产出），并附上它所属的
   * 尝试号与会话，供界面标注来源 / 复用既有文件打开入口。 */
  interruptedTasks: {
    id: string;
    title: string;
    reason: string;
    attempts: number;
    assignee: string;
    /** Latest run, independently of the older run that may own the retained file. */
    lastAttemptSession?: string;
    artifact?: string;
    artifactAttempt?: number;
    artifactSession?: string;
  }[];
}

export interface RailTeamRow {
  key: string;
  tenure: string;
  label: string;
  count: number;
  archived: number;
  projects: string[];
}

export interface RailResident {
  id: string;
  name: string;
  /** **F-14（2026-09-27）**：只带**角色词**（岗位库 `title`）；载荷没给就空串——**不再带 `role` slug**。 */
  role_title: string;
  domain: string;
  archived: boolean;
  instances: number;
}

export interface RailView {
  projects: RailProject[];
  teamRows: RailTeamRow[];
  residents: RailResident[];
  /** 跨项目的「需要你」聚合（B3 §1：聚合在顶部）。 */
  needsYouTotal: number;
}

/** **成员这一行怎么念**（Owner 2026-09-27，F-13／F-14／F-15）：
 *  · **角色词只认 `roles[].title`**（＝载荷的 `role_title`）——没有就**空着**，**不再回退到 `role` slug**
 *    （`course-designer` 这种机器词不许露到界面上）；
 *  · **名字与角色逐字相同 ⇒ 只显示名字**（不把同一件事说两遍）；否则显示 `名字 · 角色`（角色是灰字那一格）。
 *  **一处规则、四个落点共用**：面板成员行／左栏项目员工行／左栏「我的团队」／看板行。 */
export function memberLabelOf(name?: string, role?: string): { name: string; role: string } {
  const who = String(name || "");
  const what = String(role || "");
  return { name: who, role: what && what !== who ? what : "" };
}

/** **唯一的那个分隔符**（F-29，2026-09-27）：名字与角色之间是**一个空格-点-空格**。
 *  V 在轻夹具上抓到两处不一致——面板成员行拼成了 `名字 · · 角色`（多点了一次），
 *  左栏员工行拼成了 `名字· 角色`（点前少一个空格）⇒ 现在**由这一处吐出最终串**，四个落点只渲染它。 */
export function memberRoleSuffixOf(name?: string, role?: string): string {
  const { role: shown } = memberLabelOf(name, role);
  return shown ? ` · ${shown}` : "";
}

/** **这一行最终怎么念**（名字，或 `名字 · 角色`）——一样是给"只渲染它"的落点用的。 */
export function memberDisplayTextOf(name?: string, role?: string): string {
  const { name: who } = memberLabelOf(name, role);
  return `${who}${memberRoleSuffixOf(name, role)}`;
}

const toMember = (m: ProjectMemberRow): RailMember => ({
  id: m.id,
  name: m.name,
  roleId: m.role,
  roleLabel: m.role_title || "",
  kind: m.kind,
  tenure: m.tenure,
  status: m.status,
  domain: m.domain,
  archived: Boolean(m.archived),
  isResidentInstance: Boolean(m.resident_ref),
  done: m.progress?.done ?? 0,
  total: m.progress?.total ?? 0,
  artifacts: m.artifacts ?? 0,
  sessionId: m.session_id || "",
});

const toProject = (p: ProjectRow): RailProject => {
  const counts = p.tasks || {};
  const tasksTotal = Object.values(counts).reduce((sum, n) => sum + (n || 0), 0);
  return {
    assistantManaged: p.assistant_managed === true,
    id: p.id,
    title: p.title,
    workspace: p.workspace,
    status: p.status,
    archived: p.status === "archived",
    pinned: p.pinned === true,
    pinnedAt: p.pinned_at || 0,
    pausedBy: p.paused_by || "",
    pausedAt: p.paused_at || 0,
    pausedReason: p.paused_reason || "",
    runningTasks: counts.running || 0,
    members: (p.members || []).map(toMember),
    archivedMembers: (p.archived_members || []).map(toMember),
    artifacts: p.artifacts ?? 0,
    needsYou: (p.needs_you || []).length,
    tasksAccepted: counts.accepted || 0,
    tasksTotal,
    coordinatorId: p.coordinator_agent_id,
    taskItems: p.task_items,
    queuedTasks: (p.queued_tasks || []).map((q) => ({
      id: q.id,
      title: q.title,
      assignee: q.assignee,
    })),
    interruptedTasks: (p.interrupted_tasks || []).map((t) => {
      const runs = t.runs || [];
      const last = runs.length ? runs[runs.length - 1] : undefined;
      // 保留产物：从最近一次尝试**往回**找真实登记过 artifact 的那一条（如 run1 写了
      // 文件、run2 才崩，产物属于 run1，不能因为最后一条没有 artifact 就把它藏起来）。
      let artifact: string | undefined;
      let artifactAttempt = 0;
      let artifactSession: string | undefined;
      for (let i = runs.length - 1; i >= 0; i -= 1) {
        if (runs[i]?.artifact) {
          artifact = runs[i].artifact;
          artifactAttempt = i + 1;
          artifactSession = runs[i].session_id;
          break;
        }
      }
      return {
        id: t.id,
        title: t.title,
        // 中断原因来自服务端 attempt 审计的具名原因（最新一次尝试；不猜）。
        reason: last?.reason || t.report?.detail || "",
        attempts: runs.length,
        assignee: typeof t.assignee === "string" ? t.assignee : "",
        lastAttemptSession: runs.length
          ? (typeof last?.session_id === "string" && last.session_id.trim() ? last.session_id : undefined)
          : "",
        artifact,
        artifactAttempt,
        artifactSession,
      };
    }),
  };
};

const toTeamRow = (r: TeamRow): RailTeamRow => ({
  key: r.key,
  tenure: r.tenure,
  label: r.label,
  count: r.count,
  archived: r.archived,
  projects: r.projects || [],
});

const toResident = (r: ResidentRow): RailResident => ({
  id: r.id,
  name: r.name,
  role_title: r.role_title || "",
  domain: r.domain,
  archived: Boolean(r.archived),
  instances: r.instances ?? 0,
});

/** 一次载荷 → 两个视图。**这是唯一的一份推导。** */
export function deriveRailView(overview: ProjectOverview): RailView {
  return {
    projects: (overview.projects || []).map(toProject),
    teamRows: (overview.team || []).map(toTeamRow),
    residents: (overview.residents || []).map(toResident),
    needsYouTotal: overview.needs_you_total ?? 0,
  };
}

export type ProjectLoadState = "loading" | "ready" | "error";

export interface ProjectOverviewState {
  state: ProjectLoadState;
  /** 取不到时是 null —— 界面说"取不到"，**不假装是空的**（空列表与取不到是两件事）。 */
  overview: ProjectOverview | null;
  reload: () => void;
}

/** 左栏唯一的取数口。两个视图共用它的结果（同源在结构上就成立，不靠自律）。 */
export function useProjectOverview(): ProjectOverviewState {
  const [state, setState] = useState<ProjectLoadState>("loading");
  const [overview, setOverview] = useState<ProjectOverview | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let live = true;
    const refresh = () => { live = false; setNonce(n => n + 1); };
    const clear = () => { setOverview(null); setState("loading"); refresh(); };
    window.addEventListener(WALL_CHANGED, clear);
    window.addEventListener(ASSISTANT_CONTEXT_CHANGED, clear);
    window.addEventListener(PROJECTS_CHANGED, refresh);
    // include_archived=true：**归档也取回来**，默认隐藏只是视图层的过滤——这样
    // "含归档"开关不会变成第二次请求、也不会出现两份事实。
    getProjects(true)
      .then((data) => {
        if (!live) return;
        setOverview(data);
        setState("ready");
      })
      .catch(() => {
        if (!live) return;
        setOverview(null);
        setState("error");
      });
    return () => {
      live = false;
      window.removeEventListener(WALL_CHANGED, clear);
      window.removeEventListener(ASSISTANT_CONTEXT_CHANGED, clear);
      window.removeEventListener(PROJECTS_CHANGED, refresh);
    };
  }, [nonce]);

  return { state, overview, reload: () => setNonce((n) => n + 1) };
}
