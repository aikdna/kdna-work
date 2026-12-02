// B3 / P2 —— 左栏的**项目带**：一级对象是项目，不是一串会话。
//
// 需求来源：`docs/integration/project-object-model-20260921.md` §9–§14 +
// 决策 R19 / R20 / R23 / R24 / R25。三件事在这里落地：
//
// ① **一级 = 项目**：项目行展开 → 成员行，成员行带**角色徽标 / 状态 / 进度 / 产物数**；
//    跨项目的「需要你」聚合成一个数字，挂在带标题上（顶部，一眼可见）。
// ② **两个视图读同一份数据**：「按项目」与「我的团队」渲染的是 `deriveRailView()` 的
//    同一个结果——同源是结构保证，不是自律（见 projectView.ts 的说明）。
// ③ **术语来自 i18n**（R24）：常驻员工 / 项目员工 / 加入项目 / 移出项目 / 让 TA 常驻 /
//    休眠 / 归档；界面上**不出现**"雇佣 / 解雇 / 临时工 / 外包 / 花名册 / 会话 / 子员工"。
//
// 只读：这一版没有任何"用它创建/派活"的控件——写动作仍走 B1 的 service 与 CLI。
// 这不是省略：先让两个视图把同一批事实上说对，再谈在栏里动手。

import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { memberLabelOf, type RailMember, type RailProject, type RailView } from "../projectView";
import type { ProjectLoadState } from "../projectView";
import {
  type PreparedProjectFeedback,
  pauseProject,
  pauseProjectMember,
  resumeProject,
  resumeProjectMember,
  retryProjectTask,
  revealArtifact,
  runProjectTask,
  stopProjectTask,
} from "../api";
import { fileNameOf } from "../openFile";
import { Icon } from "./Icon";
import { ProjectFeedbackPanel } from "./ProjectFeedbackPanel";
// **一条共用的行菜单**（W25 前置 · 第 68 件）：会话行／员工行／这里的项目行与成员行共用同一处实现。
import { RowKebab, RowMenuPanel, rowMenuFromAnchor, rowMenuFromPoint } from "./RowMenu";

type Tab = "projects" | "team";

/** 成员的姓名圆片：和账号行用同一套几何，所以栏里只有一种"人"的形状。 */
function PersonDisc({ name }: { name: string }) {
  return (
    <span
      className="w-5 h-5 rounded-full grid place-items-center text-caption font-semibold shrink-0 bg-paper text-muted border border-line"
      aria-hidden
    >
      {(name || "?").slice(0, 1).toUpperCase()}
    </span>
  );
}

function MemberRow({ m, showArchived, projectId, onRefresh }: {
  m: RailMember; showArchived: boolean; projectId: string; onRefresh: () => void;
}) {
  const { t } = useTranslation();
  // **W25（Owner 16:3x 已批形状 · 第 69 回合）**：员工级「已暂停」＋这一行的 `⋮`／右键菜单。
  // **1 个常显动作**仍是"点这一行"（这一行不是按钮，动作在它自己的入口上）；暂停/恢复**收进
  // 那颗 hover 才出现的 `⋮`**，**不新增常显按钮**。菜单实现只有一处（`./RowMenu`）。
  const [menu, setMenu] = useState<{ id: string; top: number; left: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const paused = m.status === "paused";
  const menuOpen = menu?.id === m.id;
  const setPaused = async (next: boolean) => {
    if (busy) return;
    setMenu(null);
    setBusy(true);
    setError("");
    try {
      const result = next
        ? await pauseProjectMember(projectId, m.id)
        : await resumeProjectMember(projectId, m.id);
      // 后端拒绝时**原样显示后端那句人话**（同一个句子，不在界面另写一遍）。
      if (!result.ok) setError(result.error || "");
    } catch (err) {
      setError(String((err as Error)?.message || err));
    } finally {
      setBusy(false);
      onRefresh();
    }
  };
  // **名字与角色逐字相同 ⇒ 只显示名字**（Owner 2026-09-27）：这一行本来就有"角色徽标"那一格，
  // 所以规则在这里的落法就是——**同字时那一格不出现**（不把同一件事说两遍）。
  const label = memberLabelOf(m.name, m.roleLabel);
  return (
    <div
      /* **第 82 回合**：同上一行——成员行也要带 `group`（`⋮` 的 hover／焦点现身全靠它）。 */
      className="group flex items-center gap-2 pl-6 pr-1 py-1 rounded-lg"
      data-testid="project-member-row"
      data-member-id={m.id}
      data-resident-instance={m.isResidentInstance ? "1" : "0"}
      data-archived={m.archived ? "1" : "0"}
      /* **右键 ＝ 同一个菜单**（与那颗 `⋮` 打开的是同一份状态；坐标来自指针）。 */
      onContextMenu={(event) => {
        event.preventDefault();
        setMenu(rowMenuFromPoint(m.id, event.clientX, event.clientY));
      }}
    >
      <PersonDisc name={m.name} />
      <span className="min-w-0 flex-1 truncate text-caption text-ink" title={m.name}>
        {m.name}
      </span>
      {/* ① 角色徽标 */}
      {label.role && (
        <span
          className="shrink-0 rounded px-1 text-caption bg-paper border border-line text-muted"
          data-testid="project-member-role"
        >
          {label.role}
        </span>
      )}
      {/* 任期（常驻员工 / 项目员工）——只在分身与项目员工有区别时才说话 */}
      <span className="shrink-0 text-caption text-faint" data-testid="project-member-tenure">
        {m.tenure === "resident"
          ? t("projects.tenureResident")
          : t("projects.tenureProject")}
      </span>
      {/* ② 状态 —— **一个状态只有一个说法**（第 69 回合）：暂停**不再落进"在岗"那一支**，
          而是变成这一行的那枚徽标（词条复用既有的 `projects.statePaused`，不另造近义词）。 */}
      {paused ? (
        <span
          className="shrink-0 rounded px-1 text-caption font-semibold text-ink bg-faint/30"
          data-testid="project-member-paused-badge"
          title={t("projects.statePaused")}
        >
          {t("projects.statePaused")}
        </span>
      ) : (
        <span className="shrink-0 text-caption text-faint" data-testid="project-member-status">
          {m.status === "queued"
            ? t("projects.statusQueued")
            : m.status === "ended"
              ? t("projects.statusEnded")
              : t("projects.statusActive")}
        </span>
      )}
      {/* ③ 进度 */}
      <span
        className="shrink-0 text-caption text-muted tabular-nums"
        data-testid="project-member-progress"
        title={t("projects.memberProgressTitle")}
      >
        {t("projects.memberProgress", { done: m.done, total: m.total })}
      </span>
      {/* ④ 产物数 */}
      <span
        className="shrink-0 text-caption text-muted tabular-nums"
        data-testid="project-member-artifacts"
        title={t("projects.memberArtifactsTitle")}
      >
        {t("projects.memberArtifacts", { count: m.artifacts })}
      </span>
      {showArchived && m.archived && (
        <span className="shrink-0 text-caption text-faint" data-testid="project-member-archived">
          {t("projects.archivedTag")}
        </span>
      )}
      {/* **W25 员工级动作**：只在这颗 hover 才出现的 `⋮`（或右键）里，**不新增常显按钮**。 */}
      <RowKebab
        open={menuOpen}
        label={`${t("shell.sessionActions")} ${m.name}`}
        testId={`project-member-menu-${m.id}`}
        onToggle={() => setMenu(null)}
        onOpenAt={(anchor) => setMenu(rowMenuFromAnchor(m.id, anchor))}
      >
        {menuOpen && (
          <RowMenuPanel top={menu!.top} left={menu!.left}
                        testId={`project-member-menu-panel-${m.id}`}
                        onClose={() => setMenu(null)}>
            <button type="button" role="menuitem" disabled={busy}
                    data-testid={`project-member-pause-${m.id}`}
                    className="w-full flex items-center gap-2 px-2.5 py-1.5 text-caption text-left text-ink hover:bg-paper"
                    onClick={() => void setPaused(!paused)}>
              <Icon name="pause" size={13} className="shrink-0" />
              <span className="flex-1">{paused ? t("projects.resumeMember") : t("projects.pauseMember")}</span>
            </button>
          </RowMenuPanel>
        )}
      </RowKebab>
      {error && (
        <span className="shrink-0 max-w-[45%] truncate text-caption text-warnInk" role="alert"
              data-testid={`project-member-state-error-${m.id}`} title={error}>
          {error}
        </span>
      )}
    </div>
  );
}

function ProjectBlock({
  p,
  singleProject = false,
  expanded,
  onToggle,
  showArchived,
  running,
  error,
  onRun,
  retrying,
  retryError,
  onRetry,
  artifactOpening,
  artifactError,
  onOpenArtifact,
  onFeedback,
  onRefresh,
}: {
  p: RailProject;
  singleProject?: boolean;
  expanded: boolean;
  onToggle: () => void;
  showArchived: boolean;
  running: boolean;
  error: string | null;
  onRun: () => void;
  /** 正在重试的任务复合键（同一任务防重复点击；null = 没有重试在飞）。 */
  retrying: string | null;
  /** 重试失败的原因，按「项目 id:任务 id」键控——不跨任务/项目串。 */
  retryError: Record<string, string>;
  onRetry: (taskId: string) => void;
  /** 正在「打开产物」的复合键（同一任务防重复；null = 没有在飞）。 */
  artifactOpening: string | null;
  /** 打开产物失败的原因，按「项目 id:任务 id」键控。 */
  artifactError: Record<string, string>;
  onOpenArtifact: (taskId: string) => void;
  onFeedback: () => void;
  /** **W25（第 69 回合）**：暂停/恢复/立即停成功或失败之后重读这一屏（既有那条重读入口）。 */
  onRefresh: () => void;
}) {
  const { t } = useTranslation();
  const members = showArchived ? [...p.members, ...p.archivedMembers] : p.members;
  const canRun = p.queuedTasks.length > 0 && !p.archived && !p.assistantManaged;
  // **W25（Owner 16:3x 已批形状 · 第 69 回合）· 项目级**：徽标 ＋ hover `⋮`／右键的同一个菜单。
  // 菜单里三件事：**暂停项目／恢复项目**（按当前状态二选一）与**立即停**（二次确认）。
  // **不新增常显按钮**：`⋮` 只在 hover（或右键）时出现；行内那个常显动作仍是原来那个。
  const paused = p.status === "paused";
  const [menu, setMenu] = useState<{ id: string; top: number; left: number } | null>(null);
  const [confirmStop, setConfirmStop] = useState(false);
  const [busy, setBusy] = useState(false);
  const [stateError, setStateError] = useState("");
  const menuOpen = menu?.id === p.id;
  const runAction = async (fn: () => Promise<{ ok: boolean; error?: string }>) => {
    if (busy) return;
    setMenu(null);
    setConfirmStop(false);
    setBusy(true);
    setStateError("");
    try {
      const result = await fn();
      // 后端拒绝 ⇒ **原样显示后端那句人话**（不在界面另写一遍；机器码不进可见文案）。
      if (!result.ok) setStateError(result.error || "");
    } catch (err) {
      setStateError(String((err as Error)?.message || err));
    } finally {
      setBusy(false);
      onRefresh();
    }
  };
  return (
    <div
      /* **第 82 回合（可达性）**：行容器必须带 `group`——`RowMenu` 的 `⋮` 靠
         `group-hover:flex`（鼠标）与 `group-focus-within:flex`（键盘）现身；**缺 `group` 时两者都是死类**
         （改前这两行正是这样：`⋮` 连鼠标悬停都不出来，只有右键可用）。 */
      className={(expanded ? "rounded-xl bg-paper/70 overflow-hidden " : "") + "group"}
      data-testid="project-row"
      data-project-id={p.id}
      data-paused={paused ? "1" : "0"}
      /* **右键 ＝ 同一个菜单**（与那颗 `⋮` 打开的是同一份状态；坐标来自指针）。 */
      onContextMenu={(event) => {
        event.preventDefault();
        setConfirmStop(false);
        setMenu(rowMenuFromPoint(p.id, event.clientX, event.clientY));
      }}
    >
      <div className="flex items-center gap-1.5 px-1.5 py-1.5">
        <button
          type="button"
          className="min-w-0 flex-1 flex items-center gap-2 px-1 py-0.5 rounded-lg text-left hover:bg-paper"
          aria-expanded={expanded}
          aria-label={expanded ? t("projects.collapseAria", { title: p.title }) : t("projects.expandAria", { title: p.title })}
          data-testid="project-row-toggle"
          onClick={onToggle}
        >
          <Icon name={expanded ? "chevronDown" : "chevronRight"} size={15} className="text-faint shrink-0" />
          <span
            className={"min-w-0 flex-1 truncate text-body " + (expanded ? "font-semibold text-ink" : "font-medium text-ink")}
            title={p.title}
          >
            {singleProject ? t("subpages.teamExecution") : p.title}
          </span>
          {p.archived && (
            <span className="shrink-0 text-caption text-faint" data-testid="project-archived-tag">
              {t("projects.archivedTag")}
            </span>
          )}
          {/* **项目级「已暂停」徽标**（Owner 16:3x 已批形状）：与「已归档」并列但**是两个词**
              ——暂停 ≠ 归档；词条复用既有的 `projects.statePaused`。 */}
          {paused && (
            <span
              className="shrink-0 text-caption font-semibold text-ink bg-faint/30 rounded-full px-1.5 leading-[15px]"
              data-testid="project-paused-badge"
              title={t("projects.statePaused")}
            >
              {t("projects.statePaused")}
            </span>
          )}
        </button>
        {/* 「需要你」是**每行**的，聚合成总数挂在带标题上（见 ProjectsBand） */}
        {p.needsYou > 0 && (
          <span
            className="shrink-0 text-caption font-semibold text-ink bg-faint/30 rounded-full px-1.5 leading-[15px]"
            data-testid="project-needs-you"
            title={t("projects.needsYou", { count: p.needsYou })}
          >
            {p.needsYou > 99 ? "99+" : p.needsYou}
          </span>
        )}
        <span className="shrink-0 text-caption text-faint tabular-nums" data-testid="project-members-count">
          {t("projects.memberCount", { count: p.members.length })}
        </span>
        <span className="shrink-0 text-caption text-faint tabular-nums" data-testid="project-progress">
          {t(singleProject ? "subpages.taskProgress" : "projects.projectProgress", { done: p.tasksAccepted, total: p.tasksTotal })}
        </span>
        <span className="shrink-0 text-caption text-faint tabular-nums" data-testid="project-artifacts">
          {t("projects.memberArtifacts", { count: p.artifacts })}
        </span>
        {/* 具名中断状态：挂在正确的项目行上（任务名 + 数量提示）。 */}
        {p.interruptedTasks.length > 0 && (
          <span
            className="shrink-0 text-caption font-semibold text-warnInk bg-warnSoft/70 rounded-full px-1.5 leading-[15px]"
            data-testid="project-interrupted-badge"
            title={t("projects.interruptedBadgeTitle", {
              count: p.interruptedTasks.length,
              task: p.interruptedTasks[0].title,
            })}
          >
            {t("projects.interruptedBadge")}
          </span>
        )}
        {canRun && (
          <button
            type="button"
            className="shrink-0 rounded-md px-1.5 text-caption border border-line text-ink hover:bg-paper disabled:opacity-50"
            data-testid={`project-run-next-${p.id}`}
            title={t("projects.runQueuedTitle")}
            disabled={running}
            onClick={(e) => {
              e.stopPropagation();
              onRun();
            }}
          >
            {running ? t("projects.runningTask") : t("projects.runQueued")}
          </button>
        )}
        {/* **W25 项目级动作**：只在这颗 hover 才出现的 `⋮`（或右键）里，**不新增常显按钮**。
            菜单里放三件事：暂停/恢复（按当前状态二选一）＋ **立即停（二次确认）**。 */}
        <RowKebab
          open={menuOpen}
          label={`${t("shell.sessionActions")} ${p.title}`}
          testId={`project-menu-${p.id}`}
          onToggle={() => { setMenu(null); setConfirmStop(false); }}
          onOpenAt={(anchor) => { setConfirmStop(false); setMenu(rowMenuFromAnchor(p.id, anchor)); }}
        >
          {menuOpen && (
            <RowMenuPanel top={menu!.top} left={menu!.left}
                          testId={`project-menu-panel-${p.id}`}
                          onClose={() => { setMenu(null); setConfirmStop(false); }}>
              <button type="button" role="menuitem" disabled={busy}
                      data-testid={`project-pause-${p.id}`}
                      className="w-full flex items-center gap-2 px-2.5 py-1.5 text-caption text-left text-ink hover:bg-paper"
                      onClick={() => void runAction(
                        paused ? () => resumeProject(p.id) : () => pauseProject(p.id),
                      )}>
                <Icon name={paused ? "play" : "pause"} size={13} className="shrink-0" />
                <span className="flex-1">{paused ? t("projects.resumeProject") : t("projects.pauseProject")}</span>
              </button>
              {/* **立即停**：只在这件项目**真的有在跑的那一轮**时出现（没在跑 ⇒ 后端也会如实拒绝，
                  但那种拒绝不该由界面主动制造）。**二次确认**在这里，与既有 `retryConfirm` 同一形状。 */}
              {p.runningTasks > 0 && (
                confirmStop ? (
                  <button type="button" role="menuitem" disabled={busy}
                          data-testid={`project-stop-confirm-${p.id}`}
                          title={t("projects.stopNowConfirm")}
                          className="w-full flex items-center gap-2 px-2.5 py-1.5 text-caption text-left font-medium text-danger hover:bg-paper"
                          onClick={() => void runAction(() => stopProjectTask(p.id))}>
                    <Icon name="stop" size={13} className="shrink-0" />
                    <span className="flex-1">{t("projects.stopNow")}</span>
                  </button>
                ) : (
                  <button type="button" role="menuitem"
                          data-testid={`project-stop-${p.id}`}
                          className="w-full flex items-center gap-2 px-2.5 py-1.5 text-caption text-left text-danger hover:bg-paper"
                          onClick={() => setConfirmStop(true)}>
                    <Icon name="stop" size={13} className="shrink-0" />
                    <span className="flex-1">{t("projects.stopNow")}</span>
                  </button>
                )
              )}
            </RowMenuPanel>
          )}
        </RowKebab>
      </div>
      {error && (
        <div className="px-2 pb-1 text-caption text-faint" data-testid="project-run-error" role="alert">
          {error}
        </div>
      )}
      {/* 暂停/恢复/立即停的拒绝原因（**后端那句人话**，原样显示；成功时这行不出现）。 */}
      {stateError && (
        <div className="px-2 pb-1 text-caption text-warnInk" data-testid="project-state-error" role="alert">
          {stateError}
        </div>
      )}
      {expanded && (
        <div className="space-y-0.5 pb-1">
          {!p.archived && !p.assistantManaged && <button type="button" data-testid={`project-feedback-${p.id}`} onClick={onFeedback}
            className="mx-3 my-1 min-h-6 rounded border border-line px-2 py-1 text-caption hover:bg-panel focus-visible:ring-2 focus-visible:ring-ink touch-manipulation">
            {t("projects.feedbackOpen")}
          </button>}
          {p.interruptedTasks.map((it) => (
            <div
              key={it.id}
              className="mx-3 my-1.5 rounded-lg border border-warnInk/25 bg-warnSoft/40 px-2 py-1.5 space-y-0.5"
              data-testid="project-interrupted-task"
              data-project-id={p.id}
              data-task-id={it.id}
            >
              <div className="flex items-start justify-between gap-2">
                <span className="min-w-0 text-caption font-semibold text-warnInk leading-snug">
                  {t("projects.interruptedTaskTitle", { title: it.title, attempts: it.attempts })}
                </span>
                {!p.archived && !p.assistantManaged && (
                  <button
                    type="button"
                    className="shrink-0 rounded-md px-1.5 text-caption border border-line text-ink hover:bg-paper disabled:opacity-50"
                    data-testid={`project-retry-${it.id}`}
                    title={t("projects.retryTitle")}
                    disabled={retrying === `${p.id}:${it.id}` || !it.assignee.trim() || typeof it.lastAttemptSession !== "string"}
                    onClick={(e) => {
                      e.stopPropagation();
                      onRetry(it.id);
                    }}
                  >
                    {retrying === `${p.id}:${it.id}` ? t("projects.retryingTask") : t("projects.retryInterrupted")}
                  </button>
                )}
              </div>
              {/* 中断原因：来自服务端 attempt 审计的具名原因（不猜）。 */}
              <div className="text-caption text-warnInk/90 leading-snug" data-testid="project-interrupted-reason">
                {it.reason
                  ? t("projects.interruptedReason", { reason: it.reason })
                  : t("projects.interruptedReasonNone")}
              </div>
              {/* 已保留产物：后端 attempt 审计里的真实路径（精确路径 + 来源尝试号），复用既有
                  文件打开入口（revealArtifact，走系统默认应用）；打开失败原样显示后端原因。 */}
              {it.artifact ? (
                <div className="flex items-center gap-2">
                  <span
                    className="min-w-0 flex-1 truncate text-caption text-faint leading-snug"
                    data-testid="project-interrupted-artifact"
                    title={it.artifact}
                  >
                    {t("projects.interruptedArtifact", { name: fileNameOf(it.artifact) })}
                    {it.artifactAttempt ? t("projects.interruptedArtifactFrom", { attempt: it.artifactAttempt }) : ""}
                  </span>
                  <button
                    type="button"
                    className="shrink-0 rounded-md px-1.5 text-caption border border-line text-ink hover:bg-paper disabled:opacity-50"
                    data-testid={`project-open-artifact-${it.id}`}
                    title={t("projects.openArtifactTitle", { path: it.artifact })}
                    disabled={artifactOpening === `${p.id}:${it.id}` || !it.artifactSession}
                    onClick={(e) => {
                      e.stopPropagation();
                      onOpenArtifact(it.id);
                    }}
                  >
                    {artifactOpening === `${p.id}:${it.id}` ? t("projects.openingArtifact") : t("projects.interruptedArtifactOpen")}
                  </button>
                </div>
              ) : (
                <div className="text-caption text-faint leading-snug" data-testid="project-interrupted-artifact">
                  {t("projects.interruptedArtifactNone")}
                </div>
              )}
              {artifactError[`${p.id}:${it.id}`] && (
                <div
                  className="text-caption text-warnInk leading-snug"
                  data-testid={`project-open-artifact-error-${it.id}`}
                  role="alert"
                >
                  {artifactError[`${p.id}:${it.id}`]}
                </div>
              )}
              <div className="text-caption text-faint leading-snug">
                {t("projects.retryExplain")}
              </div>
              {retryError[`${p.id}:${it.id}`] && (
                <div
                  className="text-caption text-warnInk leading-snug"
                  data-testid={`project-retry-error-${it.id}`}
                  role="alert"
                >
                  {retryError[`${p.id}:${it.id}`]}
                </div>
              )}
            </div>
          ))}
          {members.length === 0 ? (
            <div className="pl-6 pr-2 py-1 text-caption text-faint" data-testid="project-no-members">
              {t("projects.noMembers")}
            </div>
          ) : (
            members.map((m) => (
              <MemberRow key={m.id} m={m} showArchived={showArchived}
                         projectId={p.id} onRefresh={onRefresh} />
            ))
          )}
        </div>
      )}
    </div>
  );
}

/** 带标题 + 两个视图 + 跨项目的「需要你」聚合。 */
export function ProjectsBand({
  state,
  view,
  onRefresh,
  onComposeFeedback,
  feedbackContextKey,
  initialTab = "projects",
  details = false,
  singleProject = false,
}: {
  state: ProjectLoadState;
  /** 两个视图的**同一份**推导结果（projectView.deriveRailView）。 */
  view: RailView | null;
  onRefresh: () => void;
  onComposeFeedback?: (draft: PreparedProjectFeedback) => boolean;
  feedbackContextKey?: string;
  initialTab?: Tab;
  details?: boolean;
  singleProject?: boolean;
}) {
  const { t } = useTranslation();
  const [tab, setTab] = useState<Tab>(initialTab);
  const [showArchived, setShowArchived] = useState(details);
  const [expanded, setExpanded] = useState<Record<string, boolean>>(details ? Object.fromEntries((view?.projects || []).map(p => [p.id, true])) : {});
  const [runningProject, setRunningProject] = useState<string | null>(null);
  const [runError, setRunError] = useState<Record<string, string>>({});
  const [retryingTask, setRetryingTask] = useState<string | null>(null);
  const [retryError, setRetryError] = useState<Record<string, string>>({});
  const [openingArtifact, setOpeningArtifact] = useState<string | null>(null);
  const [artifactError, setArtifactError] = useState<Record<string, string>>({});
  const [feedbackProjectId, setFeedbackProjectId] = useState<string | null>(null);
  useEffect(() => { setFeedbackProjectId(null); }, [feedbackContextKey]);
  const feedbackProject = view?.projects.find((p) => p.id === feedbackProjectId && !p.archived);

  const projects = useMemo(
    () => (view ? view.projects.filter((p) => showArchived || !p.archived) : []),
    [view, showArchived],
  );
  // 团队行：默认只数"还在岗"的（count - archived）；整行都归档了就默认不出现。
  const teamRows = useMemo(() => {
    if (!view) return [];
    return view.teamRows
      .map((r) => ({ ...r, live: Math.max(0, r.count - r.archived) }))
      .filter((r) => showArchived || r.live > 0);
  }, [view, showArchived]);
  const residents = useMemo(
    () => (view ? view.residents.filter((r) => showArchived || !r.archived) : []),
    [view, showArchived],
  );

  const needsYou = view?.needsYouTotal ?? 0;

  const handleRun = async (projectId: string) => {
    const project = projects.find((p) => p.id === projectId);
    const task = project?.queuedTasks?.[0];
    if (!project || !task || runningProject) return;
    setRunningProject(projectId);
    setRunError((e) => ({ ...e, [projectId]: "" }));
    try {
      // 真实执行器（M1-3）：跑队列里的下一件。后端幂等：不在排队的任务不重复派发。
      // Overview rows have no verified followup metadata. Preserve this entrance
      // as a host-workspace run; it never supplies a client workspace override.
      await runProjectTask(projectId, task.id, undefined);
    } catch (err) {
      setRunError((e) => ({
        ...e,
        [projectId]: t("projects.runFailed", { error: String((err as Error)?.message || err) }),
      }));
    } finally {
      setRunningProject(null);
      onRefresh();
    }
  };

  // 显式恢复：点击前绝不自动重放；确认只发一次对应 retry；处理中防重复；失败不回写状态。
  // 状态键 = 「项目 id:任务 id」——刷新/切项目/两个项目同名任务都不串对象。
  const retryKey = (projectId: string, taskId: string) => `${projectId}:${taskId}`;
  // 同步重入锁：同一 tick 里的第二次点击在请求发出**之前**就被挡掉（不依赖 React 状态
  // 批次/disabled 是否已刷新）。确认被拒不占用锁；请求结束时 finally 释放。
  const retryLock = useRef<Record<string, boolean>>({});
  const handleRetry = async (projectId: string, taskId: string) => {
    const key = retryKey(projectId, taskId);
    if (retryLock.current[key]) return; // 同一任务已在飞：第二次请求直接拒掉
    if (retryingTask) return;
    const project = projects.find((p) => p.id === projectId);
    const task = project?.interruptedTasks.find((it) => it.id === taskId);
    if (!project || !task || project.archived || !task.assignee.trim()
        || typeof task.lastAttemptSession !== "string") return;
    const observed = { attemptSessionId: task.lastAttemptSession, assignee: task.assignee };
    const confirmed = window.confirm(
      t("projects.retryConfirm", { title: task.title }),
    );
    if (!confirmed) return; // 用户拒绝 → 不发请求、不占锁，中断状态与产物原样保留
    retryLock.current[key] = true;
    setRetryingTask(key);
    setRetryError((e) => {
      const next = { ...e };
      delete next[key];
      return next;
    });
    try {
      // 后端只记录确认并把任务放回排队队列（run_once:false），不在这里重复执行。
      await retryProjectTask(projectId, taskId, true, observed);
    } catch (err) {
      // 后端拒绝 / 网络错误：诚实显示原因；中断状态与已保留产物不动。
      setRetryError((e) => ({
        ...e,
        [key]: t("projects.retryFailed", { error: String((err as Error)?.message || err) }),
      }));
    } finally {
      delete retryLock.current[key];
      setRetryingTask(null);
      onRefresh();
    }
  };

  // 查看保留产物：复用既有会话产物入口（revealArtifact，系统默认应用打开），不另造
  // 文件读取 API。会话可能已随重启失效——打开失败原样显示后端原因，产物本身不动。
  const handleOpenArtifact = async (projectId: string, taskId: string) => {
    const project = projects.find((p) => p.id === projectId);
    const task = project?.interruptedTasks.find((it) => it.id === taskId);
    if (!project || !task?.artifact || !task.artifactSession) return;
    const key = retryKey(projectId, taskId);
    if (openingArtifact) return;
    setOpeningArtifact(key);
    setArtifactError((e) => {
      const next = { ...e };
      delete next[key];
      return next;
    });
    try {
      // 真实接口契约（app.py:1168 / manager.py:2356）：失效路径等业务拒绝返回
      // HTTP200 + {ok:false, error:具名原因}，不会抛异常——必须显式消费 result。
      const result = await revealArtifact(task.artifactSession, task.artifact, "open");
      if (result.ok === false) {
        setArtifactError((e) => ({
          ...e,
          [key]: t("projects.openArtifactFailed", { error: result.error || "open declined" }),
        }));
      }
    } catch (err) {
      // 断网/HTTP 非 2xx 等异常路径：原样显示，不吞。
      setArtifactError((e) => ({
        ...e,
        [key]: t("projects.openArtifactFailed", { error: String((err as Error)?.message || err) }),
      }));
    } finally {
      setOpeningArtifact(null);
    }
  };
  const tabButton = (id: Tab, label: string) => (
    <button
      key={id}
      type="button"
      role="radio"
      aria-checked={tab === id}
      tabIndex={tab === id ? 0 : -1}
      data-testid={`projects-tab-${id}`}
      className={
        "flex-1 rounded-md px-2 py-0.5 text-caption " +
        (tab === id ? "bg-panel text-ink shadow-sm" : "text-muted hover:text-ink")
      }
      onClick={() => setTab(id)}
    >
      {label}
    </button>
  );

  return (
    <div data-testid="projects-band">
      {!singleProject && <div className="flex items-center gap-1.5 px-1 py-1">
        <Icon name="folder" size={14} className="text-faint shrink-0" />
        <span className="flex-1 text-caption font-semibold text-muted" data-testid="projects-band-title">
          {t(singleProject ? "subpages.teamExecution" : "projects.bandTitle")}
        </span>
        {/* 跨项目的「需要你」聚合——带标题上，两个视图都在场 */}
        {needsYou > 0 && (
          <span
            className="shrink-0 text-caption font-semibold text-ink bg-faint/30 rounded-full px-1.5 leading-[15px]"
            data-testid="projects-needs-you"
            title={t("projects.needsYou", { count: needsYou })}
          >
            {needsYou > 99 ? "99+" : needsYou}
          </span>
        )}
        <button
          type="button"
          className="shrink-0 text-faint hover:text-ink rounded p-0.5"
          data-testid="projects-refresh"
          aria-label={t("common.refresh")}
          title={t("common.refresh")}
          onClick={onRefresh}
        >
          <Icon name="refresh" size={13} />
        </button>
      </div>}

      {!details && <div
        className="flex items-center gap-1 rounded-lg bg-paper p-0.5 mx-1 mb-1"
        role="radiogroup"
        aria-label={t("projects.viewSwitchAria")}
        data-testid="projects-view-switch"
      >
        {tabButton("projects", t("projects.tabProjects"))}
        {tabButton("team", t("projects.tabTeam"))}
      </div>}

      {state === "loading" && (
        <div className="px-2 py-1.5 text-caption text-faint" data-testid="projects-loading">
          {t("common.loading")}
        </div>
      )}
      {state === "error" && (
        <div className="px-2 py-1.5 text-caption text-faint leading-snug" data-testid="projects-load-failed">
          {t("projects.loadFailed")}
        </div>
      )}

      {state === "ready" && (
        <>
          {tab === "projects" && feedbackProject && <ProjectFeedbackPanel key={`${feedbackProject.id}:${feedbackContextKey}`} project={feedbackProject} onCompose={onComposeFeedback} onClose={() => {
            setFeedbackProjectId(null);
            document.querySelector<HTMLButtonElement>(`[data-testid="project-feedback-${feedbackProject.id}"]`)?.focus();
          }} />}
          {!singleProject && <div className="flex items-center px-2 pb-1">
            <label
              className="flex items-center gap-1.5 text-caption text-faint cursor-pointer select-none"
              data-testid="projects-include-archived-label"
            >
              <input
                type="checkbox"
                className="accent-ink"
                checked={showArchived}
                data-testid="projects-include-archived"
                onChange={(e) => setShowArchived(e.target.checked)}
              />
              {t("projects.includeArchived")}
            </label>
          </div>}

          {tab === "projects" ? (
            <div className="space-y-0.5" data-testid="projects-view">
              {projects.length === 0 ? (
                <div className="px-2 py-1.5 text-caption text-faint leading-snug" data-testid="projects-empty-hint">
                  {t("projects.emptyHint")}
                </div>
              ) : (
projects.map((p) => (
                    <ProjectBlock
                      key={p.id}
                      p={p}
                      singleProject={singleProject}
                      expanded={Boolean(expanded[p.id])}
                      onToggle={() => setExpanded((e) => ({ ...e, [p.id]: !e[p.id] }))}
                      showArchived={showArchived}
                      running={runningProject === p.id}
                      error={runError[p.id] || null}
                      onRun={() => handleRun(p.id)}
                      retrying={retryingTask}
                      retryError={retryError}
                      onRetry={(taskId) => handleRetry(p.id, taskId)}
                      artifactOpening={openingArtifact}
                      artifactError={artifactError}
                      onOpenArtifact={(taskId) => handleOpenArtifact(p.id, taskId)}
                      onFeedback={() => setFeedbackProjectId(p.id)}
                      onRefresh={onRefresh}
                    />
                  ))
              )}
            </div>
          ) : (
            <div className="space-y-1" data-testid="team-view">
              <div className="px-1.5 pt-0.5 text-caption font-semibold text-faint" data-testid="team-residents-title">
                {t("projects.teamResidents")}
              </div>
              {residents.length === 0 ? (
                <div className="px-2 text-caption text-faint" data-testid="team-residents-empty">
                  {t("projects.teamResidentsNone")}
                </div>
              ) : (
                residents.map((r) => (
                  <div
                    key={r.id}
                    className="flex items-center gap-2 px-1.5 py-1 rounded-lg"
                    data-testid="team-resident-row"
                    data-resident-id={r.id}
                  >
                    <PersonDisc name={r.name} />
                    <span className="min-w-0 flex-1 truncate text-body text-ink" title={r.name}>
                      {r.name}
                    </span>
                    {r.domain && (
                      <span className="shrink-0 text-caption text-faint" data-testid="team-resident-domain">
                        {r.domain}
                      </span>
                    )}
                    <span className="shrink-0 text-caption text-muted tabular-nums" data-testid="team-resident-instances">
                      {t("projects.residentInstances", { count: r.instances })}
                    </span>
                    {r.archived && (
                      <span className="shrink-0 text-caption text-faint" data-testid="team-resident-archived">
                        {t("projects.archivedTag")}
                      </span>
                    )}
                  </div>
                ))
              )}

              <div className="px-1.5 pt-1 text-caption font-semibold text-faint" data-testid="team-project-title">
                {t("projects.teamProject")}
              </div>
              {teamRows.length === 0 ? (
                <div className="px-2 text-caption text-faint" data-testid="team-project-empty">
                  {t("projects.teamProjectNone")}
                </div>
              ) : (
                teamRows.map((r) => (
                  <div
                    key={r.key}
                    className="flex items-center gap-2 px-1.5 py-1 rounded-lg"
                    data-testid="team-row"
                    data-team-key={r.key}
                    data-live={r.live}
                    data-count={r.count}
                    data-archived={r.archived}
                  >
                    <span className="min-w-0 flex-1 truncate text-body text-ink" title={r.label}>
                      {r.label}
                    </span>
                    <span className="shrink-0 text-caption text-muted tabular-nums" data-testid="team-row-count">
                      {t("projects.teamCount", { count: showArchived ? r.count : r.live })}
                    </span>
                    {showArchived && r.archived > 0 && (
                      <span className="shrink-0 text-caption text-faint" data-testid="team-row-archived">
                        {t("projects.archivedCount", { count: r.archived })}
                      </span>
                    )}
                    <span className="shrink-0 text-caption text-faint tabular-nums" data-testid="team-row-projects">
                      {t("projects.teamProjects", { count: r.projects.length })}
                    </span>
                  </div>
                ))
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
