import { useState } from "react";
import { useTranslation } from "react-i18next";
import { memberLabelOf, memberRoleSuffixOf, type RailView, type ProjectLoadState } from "../projectView";
import { Icon, type IconName } from "./Icon";
import { ProjectsBand } from "./ProjectsRail";
import { SidebarActivity } from "./SidebarActivity";

/** 成员的徽标为「人」：一行只保留一个头像图标和一个名称；常驻成员不改图标，只在头像上加一颗绿点。 */
const MEMBER_ICON: IconName = "person";

export function ProjectNavigation({ state, view, onRefresh, onOpen, onDetails, onCreateProject, selected }: {
  state: ProjectLoadState; view: RailView | null; onRefresh: () => void;
  /** `memberId`（可选）：点击成员行时传入，用于进入对应的成员视图。 */
  onOpen: (projectId: string, taskId?: string, memberId?: string) => void;
  onDetails?: (projectId: string, coordinatorId?: string) => void;
  /** 项目区标题右侧的「＋」创建入口。 */
  onCreateProject?: () => void;
  /** 当前右侧打开的成员上下文：左栏选中态需与右区保持同步；`null` 时不选中成员行。 */
  selected?: { projectId?: string; memberId?: string } | null;
}) {
  const { t } = useTranslation();
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const projects = (view?.projects || []).filter(p => !p.archived);
  const sel = selected || null;
  return <section data-testid="project-navigation" aria-label={t("shell.projects")}>
    <div className="flex items-center px-1.5 mb-1">
      <h2 className="flex-1 text-caption font-medium text-faint">{t("shell.projects")}</h2>
      {onCreateProject && <button className="project-nav-tool" data-testid="project-new" aria-label={t("shell.newProject")} title={t("shell.newProject")} onClick={event=>{event.currentTarget.focus({preventScroll:true});onCreateProject();}}><Icon name="plus" size={13}/></button>}
    </div>
    {state === "loading" && <p className="project-nav-note">{t("common.loading")}</p>}
    {state === "error" && <p role="status" className="project-nav-note">{t("projects.loadFailed")} <button type="button" className="assistant-text-button" onClick={onRefresh}>{t("common.retry")}</button></p>}
    {state === "ready" && !projects.length && <p className="project-nav-note">{t("projectNav.empty")}</p>}
    {state === "ready" && projects.map(p => {
      const open = !closed.has(p.id);
      // 定稿 §一（逐字）：「项目——一行一个项目；展开＝**负责人 ＋ 员工**」。
      // ⇒ 展开的子行是**人**，不是任务：**任务行不占左栏一层**（它属于"活"，在员工面／项目面里看）。
      const owner = p.members.find(m => m.id === p.coordinatorId) || null;
      const employees = p.members.filter(m => m.id !== p.coordinatorId);
      return <div key={p.id} className="project-nav-group">
        {/* 这个人所在的项目的行：给一层很轻的底，说明"亮着的那一行在这个项目里"。 */}
        <div className={"project-nav-heading" + (sel?.projectId === p.id ? " bg-ink/[0.03] rounded-lg" : "")}>
          <button className="project-nav-folder" aria-expanded={open} onClick={() => setClosed(value => { const next = new Set(value); if (open) next.add(p.id); else next.delete(p.id); return next; })}>
            <Icon name="folder" size={16}/><span className="truncate">{p.title}</span><Icon name={open ? "chevronDown" : "chevronRight"} size={12}/>
          </button>
          <SidebarActivity running={p.runningTasks > 0} testId={`project-running-${p.id}`} />
          <button className="project-nav-tool" aria-label={`${p.title} · ${t("projectNav.details")}`} title={t("projectNav.details")}
            onClick={event=>{event.currentTarget.focus({preventScroll:true});if(onDetails)onDetails(p.id,p.coordinatorId||undefined);else onOpen(p.id,undefined,p.coordinatorId||undefined);}}>
            <Icon name="sliders" size={13}/>
          </button>
        </div>
        {open && <div className="project-nav-children">
          {/* 负责人行只呈现一个头像（强调色描边）和一个名称，避免重复角色标签。 */}
          {owner && <button
            type="button"
            className="project-nav-member flex w-full items-center gap-2 px-1.5 py-1 rounded-lg text-left"
            data-testid="project-owner-line"
            data-owner-id={p.coordinatorId || ""}
            aria-current={sel?.projectId === p.id && sel?.memberId === p.coordinatorId ? "page" : undefined}
            /* 负责人行同样可点击，传入 coordinatorId 进入对应成员界面。 */
            onClick={() => onOpen(p.id, undefined, p.coordinatorId || undefined)}
          >
            <span className="relative grid place-items-center w-[18px] h-[18px] shrink-0 rounded-full bg-paper border border-accent text-accent" aria-hidden
                  data-testid="project-owner-badge"><Icon name={MEMBER_ICON} size={12}/></span>
            {owner && <span className="project-nav-member-name min-w-0 flex-1 truncate text-caption text-ink" title={owner.name}>{owner.name}</span>}
          </button>}
          {/* 员工：**一个小头像图标（人） ＋ 一个名称**；角色不写字（留在 title 里），
              **常驻只点一颗绿点**——一行只有一个身份。 */}
          {employees.map(m => ((label) => <button key={m.id} type="button"
            className="project-nav-member flex w-full items-center gap-2 px-1.5 py-1 rounded-lg text-left"
            data-testid="project-employee-line" data-member-id={m.id} data-resident-instance={m.isResidentInstance ? "1" : "0"}
            aria-current={sel?.projectId === p.id && sel?.memberId === m.id ? "page" : undefined}
            onClick={() => onOpen(p.id, undefined, m.id)}>
            <span className="relative grid place-items-center w-[18px] h-[18px] shrink-0 rounded-full bg-paper border border-lineStrong text-muted" aria-hidden data-testid="project-employee-badge">
              <Icon name={MEMBER_ICON} size={12}/>
              {m.tenure === "resident" && <span className="absolute -right-0.5 -bottom-0.5 w-[7px] h-[7px] rounded-full bg-ok border border-paper" data-testid="project-employee-resident-dot"/>}
            </span>
            <span className="project-nav-member-name min-w-0 flex-1 truncate text-caption text-ink" title={[m.name, m.roleLabel].filter(Boolean).join(" · ")}>{label.name}</span>
            {/* 角色词来自 `roles[].title`；名字与角色相同时只显示名字，否则按 `memberRoleSuffixOf` 追加 ` · 角色`。 */}
            {label.role && <span className="max-w-[45%] truncate text-caption text-muted" data-testid="project-employee-role">{memberRoleSuffixOf(m.name, m.roleLabel)}</span>}
          </button>)(memberLabelOf(m.name, m.roleLabel)))}
          {!owner && !employees.length && <p className="project-nav-note">{t("projects.noMembers")}</p>}
        </div>}
      </div>;
    })}
  </section>;
}

export { ProjectDetailView } from "./ProjectDetailView";

export function ProjectTeams({state,view,onRefresh,open,historyOpen,onOpenChange,onHistoryOpenChange,onOpenArchivedProject}:{
  state:ProjectLoadState;view:RailView|null;onRefresh:()=>void;open:boolean;historyOpen:boolean;
  onOpenChange:(open:boolean)=>void;onHistoryOpenChange:(open:boolean)=>void;
  onOpenArchivedProject:(project:{id:string;title:string},trigger:HTMLButtonElement)=>void;
}) {
  const { t } = useTranslation();
  const archived=(view?.projects||[]).filter(project=>project.archived);
  return <details className="mb-t4 border-b border-line pb-t3" open={open} data-testid="project-teams-disclosure">
    <summary className="cursor-pointer text-body py-t2" data-testid="project-teams-summary" onClick={event=>{event.preventDefault();onOpenChange(!open);}}>{t("projectNav.team")}</summary>
    <ProjectsBand state={state} view={view} onRefresh={onRefresh} initialTab="team" details />
    <details className="subpage-disclosure mt-t3" open={historyOpen} data-testid="project-history-disclosure">
      <summary data-testid="project-history-summary" onClick={event=>{event.preventDefault();onHistoryOpenChange(!historyOpen);}}>{t("projectNav.history")}</summary>
      {state==="loading"&&<p role="status" className="text-caption text-muted">{t("common.loading")}</p>}
      {state==="error"&&<p role="status" className="text-caption text-muted">{t("projects.loadFailed")} <button type="button" className="assistant-text-button" onClick={onRefresh}>{t("common.retry")}</button></p>}
      {state==="ready"&&<ul className="space-y-t2" data-testid="project-history-list">
        {archived.map(project=><li key={project.id}><button type="button" className="project-text-action" data-testid="project-history-open" data-project-id={project.id}
          onClick={event=>onOpenArchivedProject({id:project.id,title:project.title},event.currentTarget)}>{project.title}</button></li>)}
        {!archived.length&&<li className="text-caption text-muted">{t("projectNav.historyEmpty")}</li>}
      </ul>}
    </details>
  </details>;
}
