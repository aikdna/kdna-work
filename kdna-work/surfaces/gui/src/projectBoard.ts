import type {ProjectOwnerDelivery} from "./api";

// Project lifecycle is authoritative; execution summaries only describe current task facts.
export type ProjectState = "unstarted" | "running" | "paused" | "archived" | "awaiting" | "settled" | "stopped" | "idle";
type TaskLike = {status?:string;runs?:unknown[]};
export function projectLifecycleOf(project:{status?:string}|null|undefined){
  return project?.status==="archived"?"archived":project?.status==="paused"?"paused":"active";
}
export function projectStateOf(project:{status?:string;tasks?:TaskLike[]}|null|undefined):ProjectState{
  const lifecycle=projectLifecycleOf(project);
  if(lifecycle!=="active")return lifecycle;
  const tasks=(project?.tasks||[]).filter(Boolean);
  if(tasks.some(task=>task.status==="running"))return "running";
  if(tasks.some(task=>task.status==="reported"))return "awaiting";
  if(tasks.length&&tasks.every(task=>task.status==="accepted"))return "settled";
  if(tasks.some(task=>task.status==="interrupted"||task.status==="failed"))return "stopped";
  if(tasks.some(task=>(task.runs?.length||0)>0))return "idle";
  return "unstarted";
}
const STATE_KEYS:Record<ProjectState,string>={
  unstarted:"projects.stateUnstarted",running:"projects.stateRunning",paused:"projects.statePaused",archived:"projects.archivedTag",
  awaiting:"projects.stateAwaiting",settled:"projects.stateSettled",stopped:"projects.stateStopped",idle:"projects.stateIdle",
};
export function projectStateKeyOf(state:ProjectState):string{return STATE_KEYS[state];}

export interface BoardRow {
  id: string;
  title: string;
  /** 负责人显示名（查不到时由调用方给占位文案）。 */
  owner: string;
  /** **负责人的角色词**（只认载荷的 `role_title`；没有就空）——Owner 2026-09-27 的显示规则要用它。 */
  ownerRole?: string;
  /** 活的原始状态取值（文案由界面查 `projectNav.<status>`）。 */
  status: string;
  artifacts: number;
}

export interface BoardData {
  total: number;
  running: number;
  awaiting: number;
  queued: number;
  /** W14③（2026-09-27）：**无主**的活（没有负责人；例如成员被移出项目之后）。
   *  与后端 `battle_map` 的 `unassigned`／`/v1/projects/{id}` 的 `unassigned` 同一个口径，
   *  让"**总 ＝ Σ各成员手上的 ＋ 无主**"这一条**一处可核**（只加读数，不改界面）。 */
  unassigned: number;
  rows: BoardRow[];
}

/** 一次尝试的最小面（F-11：中断原因就写在**这次尝试**那一条 `run` 上，见 `service.py:1823`）。 */
export type ProjectTaskRunLike = { status?: string; reason?: string; session_id?: string; purpose?: string; started_at?: number; ended_at?: number };

/** 一件活的最小面（既有 `ProjectTaskDetail` 的用得上那几个字段）。 */
export type ProjectTaskLike = { id: string; title: string; status?: string; assignee?: string; role_id?: string;
  runs?: ProjectTaskRunLike[];
  /** **第 32 回合**：服务端算好的判定（**只读**）——`blocked_by`＝它等的那件活（没有 ⇒ null）；`startable`＝现在就能开工。 */
  blocked_by?: { id: string; title: string } | null; startable?: boolean };

/** 一个人的最小面（既有 `ProjectMemberRow` 的用得上那几个字段）。 */
export type ProjectMemberLike = {
  id: string;
  name: string;
  /** 岗位 id ／ 岗位的人话标题（左栏行上的角色徽标读的就是它）。 */
  role?: string;
  role_title?: string;
  kind?: string;
  tenure?: string;
  /** **W25（第 69 回合）**：这个人**在本项目**的任职状态（＝载荷里的 `members[].status`，
   *  即 `assignment.status`）——员工面板那枚「已暂停」徽标读的就是它。 */
  status?: string;
  archived?: boolean;
  progress?: { done: number; total: number };
  artifacts?: number;
  /** W2：这个人**自己那条流**的只读指针（没有尝试 ⇒ 空/缺省）。 */
  session_id?: string;
  conversation_session_id?: string;
  conversation_writable?: boolean;
};

export type ProjectMessage = {
  id: string;
  seq: number;
  kind: "ask" | "answer" | "dispatch" | "report" | "review";
  frm: string;
  to: string;
  body: string;
  at?: number;
  refs?: { task_id?: string; coordination?: string; execution?: string; attempt?: string; in_reply_to?: string; request_key?: string };
};

export type ProjectDetailLike = {
  assistant_managed?: boolean;
  coordination?: { member_id: string; task_id: string; attempt_id: string; purpose: string } | null;
  owner_deliveries?: ProjectOwnerDelivery[];
  project?: {
    id?: string;
    status?: string;
    title?: string;
    goal?: string;
    coordinator_agent_id?: string;
    assistant_review_member?: string;
    messages?: ProjectMessage[];
    tasks?: ProjectTaskLike[];
    artifacts?: { task_id?: string }[];
    /** 这个项目的岗位（D-17 的"加人"表单要给一个岗位选择；载荷里本来就有）。 */
    roles?: { id: string; title?: string }[];
  };
  members?: ProjectMemberLike[];
  archived_members?: ProjectMemberLike[];
  needs_you?: {kind:string;id:string;text:string}[];
  /** W14③：后端 `/v1/projects/{id}` 给的**无主**计数（有就用它 ⇒ 与 `battle_map` 同源；没有才自己数）。 */
  unassigned?: number;
};

/** 这个项目里的**某个人**——"点员工之后那一屏"只从这一处读人（唯一推导点）。 */
export function memberOf(detail: ProjectDetailLike | undefined, memberId: string | undefined): ProjectMemberLike | undefined {
  if (!memberId) return undefined;
  return [...(detail?.members || []), ...(detail?.archived_members || [])].find((m) => m.id === memberId);
}

/** **他手上的活**＝派给他的那些活（唯一一处过滤：左区那张卡与右栏那张卡读同一份）。 */
export function ownTasksOf(detail: ProjectDetailLike | undefined, memberId: string | undefined): ProjectTaskLike[] {
  if (!memberId) return [];
  return (detail?.project?.tasks || []).filter((t) => t.assignee === memberId);
}

/** A readable execution source, independent of the employee's sustained send session. */
export type RecordTarget = {projectId:string;memberId:string;taskId:string;sessionId:string};

/** Resolve only a recorded attempt and its original employee, never the task's new assignee. */
export function recordTargetOf(detail:ProjectDetailLike|undefined,taskId:string,sessionId:string):RecordTarget|undefined {
  const parts=sessionId.split("#");
  const task=detail?.project?.tasks?.find(row=>row.id===taskId);
  if(parts.length!==4||parts[0]!==detail?.project?.id||parts[2]!==taskId||!parts[1]||!parts[3]||
    !task?.runs?.some(run=>run.session_id===sessionId)||!memberOf(detail,parts[1]))return undefined;
  return {projectId:parts[0],memberId:parts[1],taskId,sessionId};
}

/** Current assignments plus this person's retained executions, including work handed to someone else. */
export function memberWorkOf(detail:ProjectDetailLike|undefined,memberId:string) {
  return (detail?.project?.tasks||[]).map(task=>({task,currentAssignment:task.assignee===memberId,
    records:(task.runs||[]).flatMap((run,index)=>{
      const target=recordTargetOf(detail,task.id,run.session_id||"");
      return target?.memberId===memberId?[{target,run,attempt:index+1}]:[];
    }),
  })).filter(row=>row.currentAssignment||row.records.length>0);
}

/** Live observation belongs to the current assignment's latest running attempt only. */
export function isCurrentRunningWorkRecord(detail:ProjectDetailLike|undefined,target:RecordTarget):boolean {
  const verified=recordTargetOf(detail,target.taskId,target.sessionId);
  const member=memberOf(detail,target.memberId);
  const task=detail?.project?.tasks?.find(row=>row.id===target.taskId);
  const latest=task?.runs?.[task.runs.length-1];
  return !!verified&&verified.projectId===target.projectId&&verified.memberId===target.memberId&&
    detail?.project?.status==="active"&&member?.status==="active"&&!member.archived&&
    task?.assignee===target.memberId&&task.status==="running"&&latest?.session_id===target.sessionId&&latest.status==="running";
}

/** Preserve the existing conversation/managed qualification as well as the stricter current-attempt gate. */
export function canRespondToWorkRecord(detail:ProjectDetailLike|undefined,target:RecordTarget):boolean {
  return isCurrentRunningWorkRecord(detail,target)&&memberOf(detail,target.memberId)?.conversation_writable!==false;
}

// ── **依赖等待（Owner Q2＝甲，2026-09-27 第 19 回合）** ─────────────────────────
//
// Owner 的语义（原话）：「也就是有一个协作体系：**谁完成、谁行动**」「这都是负责人要在最初立项
// 和后期工作中持续关注的」⇒ **全队开工**：一次把**能开工的活**都派下去；**有依赖的不硬派**，
// 标明「等待〈前件〉完成」；**前件一完成 ⇒ 被它挡着的那件自动开工**（不需要人再点）。
//
// **依赖边从哪来**：只从**既有顺序**现算——立项草稿里的 `stages[]`（`api.ts:2719`）落到项目时就是
// `project.tasks` 的**先后顺序**（`playbook.apply` 按 `zip(plan.stages, plan.tasks)` 一件一件派），
// **不新增任何数据模型、不给任务加字段**。所以这里的"前件"＝**顺序里排在它前面、还没干完的那些活**。
//
// 一件活的**终结态**只有两个：`reported`（待验收）／`accepted`（已完成）——其余（queued／running／
// interrupted／rejected）都算**没干完**，都会挡住**同一条链**里排在它后面的那件。
//
// **"链"怎么分（第 20 回合 A1 口径，2026-09-27）**：同一条链＝**同一个岗位**（`role_id`；载荷里没给
// 岗位就退回**同一个负责人** `assignee`）的活按载荷顺序串起来；**不同岗位／不同人之间没有依赖 ⇒
// 可以同时开工**——这才是 Owner 要的"**全队开工**"（今天的生成器一个阶段一件活、各阶段岗位不同 ⇒
// 立项并运行时**多条链一起开工**）。同一岗位排在后面的那件才等前面的那件（"有顺序依赖的活"）。
const FINISHED_TASK_STATES = new Set(["reported", "accepted"]);

/** **一条链的名字**：岗位优先，没给岗位就看这个人（既有字段，不新增）。都没有 ⇒ `""`（不硬造依赖）。 */
export function chainKeyOf(task: ProjectTaskLike | undefined): string {
  return String(task?.role_id || task?.assignee || "");
}

/** **它同一条链里前面那件还没干完的活**（＝它等的是谁的工作）；不是同一条链／前面都干完了 ⇒ `undefined`。 */
export function blockedByOf(detail: ProjectDetailLike | undefined, taskId: string | undefined): ProjectTaskLike | undefined {
  const tasks = detail?.project?.tasks || [];
  const index = tasks.findIndex((t) => t.id === taskId);
  if (!taskId || index < 0) return undefined;
  const self = tasks[index];
  // **判定唯一点＝服务端**（第 32 回合）：载荷给了 `blocked_by` 就**只读它**（`null` ⇒ 没在等谁）；
  // 只有**旧载荷**（没有这个字段）才回落本地的同一条口径。
  if (self && "blocked_by" in self) {
    const blocked = self.blocked_by;
    if (!blocked) return undefined;
    return tasks.find((t) => t.id === blocked.id) || { id: blocked.id, title: blocked.title };
  }
  const chain = chainKeyOf(self);
  if (!chain) return undefined;
  return tasks.slice(0, index).find(
    (t) => chainKeyOf(t) === chain && !FINISHED_TASK_STATES.has(t.status || "queued"));
}

/** **还没开工**（状态仍是 `queued`）——"要不要派它"只看这一件事。 */
export function isUnstartedTask(task: ProjectTaskLike | undefined): boolean {
  return !!task && (task.status || "queued") === "queued";
}

/** **能开工**＝还没开工 **且** 前件都干完了（依赖被挡着的**不硬派**）。 */
export function isStartable(detail: ProjectDetailLike | undefined, taskId: string | undefined): boolean {
  const task = (detail?.project?.tasks || []).find((t) => t.id === taskId);
  // **同一处口径**：载荷给了 `startable` 就**只读它**（服务端算的唯一一份）；旧载荷才本地推。
  if (task && typeof task.startable === "boolean") return task.startable;
  return isUnstartedTask(task) && !blockedByOf(detail, taskId);
}

/** **在等**＝还没开工但被前件挡着（界面据此把"待开始"改读成「等待〈前件〉完成」）。 */
export function isWaiting(detail: ProjectDetailLike | undefined, taskId: string | undefined): boolean {
  return isUnstartedTask((detail?.project?.tasks || []).find((t) => t.id === taskId)) && !!blockedByOf(detail, taskId);
}

/** **这一轮能派的活**（按载荷顺序）：前件都干完了的那些还没开工的活。
 *  **全队开工**＝把这一批一次派下去；**接力**（旧策略，可切换）＝一次只派其中**一件**。 */
export function startableTasksOf(detail: ProjectDetailLike | undefined): ProjectTaskLike[] {
  return (detail?.project?.tasks || []).filter((t) => isStartable(detail, t.id));
}

/** **一件活只有一种说法**（F-12，2026-09-27）：被前件挡着 ⇒ 说「等待〈前件〉完成」（给出前件）；
 *  否则就是它自己的状态词（界面查 `projectNav.<status>`）。**卡片与面板都走这一处**，不许各判一遍。 */
export function taskStateOf(detail: ProjectDetailLike | undefined, task: ProjectTaskLike | undefined):
  { waitingOn?: ProjectTaskLike; status: string } {
  if (!task) return { status: "" };
  const blocked = isWaiting(detail, task.id) ? blockedByOf(detail, task.id) : undefined;
  return { waitingOn: blocked, status: task.status || "queued" };
}

/** **他手上"正在被说的那一件"**：他自己按顺序的第一件还没干完的活；都干完了就看最后一件。
 *  （卡片（`EmployeeView`）与面板（"他手上的活"）读同一份 `ownTasksOf`＋同一个说法。） */
export function currentTaskOf(detail: ProjectDetailLike | undefined, memberId: string | undefined): ProjectTaskLike | undefined {
  const mine = ownTasksOf(detail, memberId);
  return mine.find((t) => !FINISHED_TASK_STATES.has(t.status || "queued")) || mine[mine.length - 1];
}

/** 项目级开工的**策略**（Owner Q2＝甲 ⇒ 默认**全队开工**；`relay` 是上一趟那套"一件一件来"的
 *  旧策略，**留着可切换**——两者共用同一批原语：**派活 ＋ 依赖等待**）。 */
export type StartStrategy = "all" | "relay";
export const DEFAULT_START_STRATEGY: StartStrategy = "all";

/** 右栏第二张卡的形态取自同一个人：**选中的是项目负责人 ⇒ 看板**（整个项目是他的活）。 */
export function subjectOfProjectDetail(detail: ProjectDetailLike | undefined, memberId: string | undefined): "coordinator" | "employee" {
  if (!memberId || memberId === detail?.project?.coordinator_agent_id) return "coordinator";
  const member = memberOf(detail, memberId);
  return member?.role === "coordinator" || member?.kind === "coordinator" ? "coordinator" : "employee";
}

/**
 * 负责人右栏第二张卡的**看板数据**（汇总 ＋ 每件活一行）。
 * 全部取自既有 `ProjectDetail` 载荷：件数／状态来自 `project.tasks`，负责人来自 `members`，
 * **产物数**按 `artifacts[].task_id` 归到那件活上——**不新增接口、不加字段**。
 */
export function projectBoardOf(detail: ProjectDetailLike | undefined): BoardData {
  const tasks = detail?.project?.tasks || [];
  const members = detail?.members || [];
  const artifacts = detail?.project?.artifacts || [];
  const nameOf = (id?: string) => (members.find((m) => m.id === id)?.name || "");
  const roleOf = (id?: string) => (members.find((m) => m.id === id)?.role_title || "");
  const rows: BoardRow[] = tasks.map((t) => ({
    id: t.id,
    title: t.title,
    owner: nameOf(t.assignee),
    ownerRole: roleOf(t.assignee),
    status: t.status || "queued",
    artifacts: artifacts.filter((a) => a.task_id === t.id).length,
  }));
  return {
    total: rows.length,
    running: rows.filter((r) => r.status === "running").length,
    awaiting: rows.filter((r) => r.status === "reported").length,
    queued: rows.filter((r) => r.status === "queued").length,
    // **一处来源优先**：后端给了就用后端那个数（与 `battle_map.unassigned` 同一条口径）；否则按行自己数。
    unassigned: typeof detail?.unassigned === "number" ? detail.unassigned : rows.filter((r) => !r.owner).length,
    rows,
  };
}

/**
 * 第二张卡的**形态**（定稿 §11.2）：**只在"负责人（总指挥）"对象上看板**；
 * **员工视图仍是"他手上的活"** ⇒ 同一时刻**只有一种形态**（互斥）。
 */
export type SecondCardForm = "board" | "own-tasks";

export function secondCardFormOf(subject: "coordinator" | "employee" | undefined): SecondCardForm {
  return subject === "coordinator" ? "board" : "own-tasks";
}
