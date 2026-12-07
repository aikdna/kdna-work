import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import {
  archiveProject,
  deleteProject,
  revealProjectWorkspace,
  unarchiveProject,
  updateProjectMetadata,
} from "../api";
import {
  memberLabelOf,
  memberRoleSuffixOf,
  type ProjectLoadState,
  type RailProject,
  type RailView,
} from "../projectView";
import { Icon, type IconName } from "./Icon";
import { ProjectsBand } from "./ProjectsRail";
import {
  RowKebab,
  RowMenuPanel,
  rowMenuFromAnchor,
  rowMenuFromPoint,
  type RowMenuState,
} from "./RowMenu";
import { SidebarActivity } from "./SidebarActivity";

/** 成员的徽标为「人」：一行只保留一个头像图标和一个名称；常驻成员不改图标，只在头像上加一颗绿点。 */
const MEMBER_ICON: IconName = "person";
const PROJECT_MENU_HEIGHT = 200;

export function ProjectNavigation({
  state,
  view,
  onRefresh,
  onOpen,
  onDetails,
  onCreateProject,
  onProjectDeleted,
  onProjectRenamed,
  selected,
}: {
  state: ProjectLoadState;
  view: RailView | null;
  onRefresh: () => void;
  /** `memberId`（可选）：点击成员行时传入，用于进入对应的成员视图。 */
  onOpen: (projectId: string, taskId?: string, memberId?: string) => void;
  onDetails?: (projectId: string, coordinatorId?: string) => void;
  /** 项目区标题右侧的「＋」创建入口。 */
  onCreateProject?: () => void;
  /** 删除项目记录成功后通知外层关闭已打开的项目主页/成员视图。 */
  onProjectDeleted?: (projectId: string) => void;
  /** 重命名项目成功后同步已打开的项目主页标题。 */
  onProjectRenamed?: (projectId: string, title: string) => void;
  /** 当前右侧打开的成员上下文：左栏选中态需与右区保持同步；`null` 时不选中成员行。 */
  selected?: { projectId?: string; memberId?: string } | null;
}) {
  const { t } = useTranslation();
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const [showArchived, setShowArchived] = useState(false);
  const [rowMenu, setRowMenu] = useState<RowMenuState | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editValue, setEditValue] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<RailProject | null>(null);
  const [modalError, setModalError] = useState<string | null>(null);
  const [modalBusy, setModalBusy] = useState<"delete" | "archive" | null>(null);

  const allProjects = view?.projects || [];
  const projects = [...allProjects.filter((p) => !p.archived)].sort(
    (a, b) => Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)),
  );
  const archivedProjects = allProjects.filter((p) => p.archived);
  const sel = selected || null;

  useEffect(() => {
    if (!deleteTarget) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !modalBusy) {
        event.preventDefault();
        setDeleteTarget(null);
        setModalError(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [deleteTarget, modalBusy]);

  const closeMenu = () => setRowMenu(null);

  const openDetailsFor = (project: RailProject) => {
    if (onDetails) onDetails(project.id, project.coordinatorId || undefined);
    else onOpen(project.id, undefined, project.coordinatorId || undefined);
  };

  const commitRename = async (project: RailProject) => {
    const next = editValue.trim();
    setEditingId(null);
    if (!next || next === project.title) return;
    setActionError(null);
    const result = await updateProjectMetadata(project.id, { title: next }).catch(() => ({
      ok: false as const,
      error: t("projectNav.actionFailed"),
    }));
    if (!result.ok) {
      setActionError(result.error || t("projectNav.actionFailed"));
      return;
    }
    onProjectRenamed?.(project.id, next);
  };

  const handleTogglePin = async (project: RailProject) => {
    setActionError(null);
    const result = await updateProjectMetadata(project.id, { pinned: !project.pinned }).catch(() => ({
      ok: false as const,
      error: t("projectNav.actionFailed"),
    }));
    if (!result.ok) setActionError(result.error || t("projectNav.actionFailed"));
  };

  const handleArchiveToggle = async (project: RailProject) => {
    setActionError(null);
    const run = project.archived ? unarchiveProject(project.id) : archiveProject(project.id);
    const result = await run.catch(() => ({
      ok: false as const,
      error: t("projectNav.actionFailed"),
    }));
    if (!result.ok) setActionError(result.error || t("projectNav.actionFailed"));
  };

  const handleModalArchive = async () => {
    if (!deleteTarget || modalBusy) return;
    setModalBusy("archive");
    setModalError(null);
    const result = await archiveProject(deleteTarget.id).catch(() => ({
      ok: false as const,
      error: t("projectNav.actionFailed"),
    }));
    setModalBusy(null);
    if (!result.ok) {
      setModalError(result.error || t("projectNav.actionFailed"));
      return;
    }
    setDeleteTarget(null);
  };

  const handleModalDelete = async () => {
    if (!deleteTarget || modalBusy) return;
    setModalBusy("delete");
    setModalError(null);
    const targetId = deleteTarget.id;
    const result = await deleteProject(targetId).catch(() => ({
      ok: false as const,
      error: t("projectNav.actionFailed"),
    }));
    setModalBusy(null);
    if (!result.ok) {
      setModalError(result.error || t("projectNav.actionFailed"));
      return;
    }
    setDeleteTarget(null);
    onProjectDeleted?.(targetId);
  };

  const handleModalRevealFolder = async () => {
    if (!deleteTarget) return;
    setModalError(null);
    const result = await revealProjectWorkspace(deleteTarget.id).catch(() => ({
      ok: false as const,
      error: t("projectNav.actionFailed"),
    }));
    if (!result.ok) setModalError(result.error || t("projectNav.actionFailed"));
  };

  const renderProjectMenu = (project: RailProject) => {
    const menuOpen = rowMenu?.id === project.id;
    const menuItem = (
      testid: string,
      icon: IconName,
      label: string,
      onClick: () => void,
      danger = false,
    ) => (
      <button
        type="button"
        className={
          "w-full flex items-center gap-2 px-2.5 py-1.5 text-caption text-left hover:bg-paper " +
          (danger ? "text-danger" : "text-ink")
        }
        data-testid={testid}
        role="menuitem"
        onClick={() => {
          closeMenu();
          onClick();
        }}
      >
        <Icon name={icon} size={13} className={"shrink-0 " + (danger ? "" : "text-muted")} />
        <span className="flex-1 truncate">{label}</span>
      </button>
    );

    return (
      <RowKebab
        open={menuOpen}
        label={`${project.title} · ${t("projectNav.actions")}`}
        testId={`project-menu-${project.id}`}
        onToggle={closeMenu}
        onOpenAt={(anchor) => setRowMenu(rowMenuFromAnchor(project.id, anchor, PROJECT_MENU_HEIGHT))}
      >
        {menuOpen && (
          <RowMenuPanel
            top={rowMenu!.top}
            left={rowMenu!.left}
            testId={`project-menu-panel-${project.id}`}
            onClose={closeMenu}
          >
            {menuItem("project-menu-details", "sliders", t("projectNav.openHome"), () =>
              openDetailsFor(project),
            )}
            {!project.archived &&
              menuItem(
                "project-menu-pin",
                "pin",
                project.pinned ? t("projectNav.unpin") : t("projectNav.pin"),
                () => {
                  void handleTogglePin(project);
                },
              )}
            {menuItem("project-menu-rename", "pencil", t("projectNav.rename"), () => {
              setEditingId(project.id);
              setEditValue(project.title);
            })}
            {menuItem(
              project.archived ? "project-menu-unarchive" : "project-menu-archive",
              "archive",
              project.archived ? t("projectNav.unarchive") : t("projectNav.archive"),
              () => {
                void handleArchiveToggle(project);
              },
            )}
            <div className="h-px bg-line my-1 mx-2" />
            {menuItem(
              "project-menu-delete",
              "trash",
              t("projectNav.delete"),
              () => {
                setModalError(null);
                setDeleteTarget(project);
              },
              true,
            )}
          </RowMenuPanel>
        )}
      </RowKebab>
    );
  };

  const deleteModal = deleteTarget ? (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      onClick={() => {
        if (!modalBusy) {
          setDeleteTarget(null);
          setModalError(null);
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="project-delete-modal-title"
        data-testid="project-delete-modal"
        className="w-full max-w-md rounded-2xl border border-line bg-panel p-5 shadow-2xl space-y-4 text-ink"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <h3 id="project-delete-modal-title" className="text-body font-semibold text-ink">
            {t("projectNav.deleteModalTitle")}
          </h3>
          <button
            type="button"
            aria-label={t("common.close")}
            disabled={modalBusy !== null}
            className="w-6 h-6 grid place-items-center rounded text-faint hover:text-ink hover:bg-paper shrink-0"
            onClick={() => {
              setDeleteTarget(null);
              setModalError(null);
            }}
          >
            <Icon name="x" size={14} />
          </button>
        </div>

        <p className="text-caption text-muted leading-relaxed">
          {t("projectNav.deleteModalBody", { title: deleteTarget.title })}
        </p>

        <div
          data-testid="project-delete-files-safe"
          className="rounded-xl border border-line bg-paper p-3 space-y-2"
        >
          <div className="flex items-center gap-2 text-caption font-medium text-ink">
            <Icon name="shield" size={14} className="shrink-0 text-ok" />
            <span>{t("projectNav.deleteModalFilesSafe")}</span>
          </div>
          <div className="space-y-1">
            <div className="text-caption text-faint">{t("projectNav.deleteModalWorkspaceLabel")}</div>
            <div
              data-testid="project-delete-workspace-path"
              className="text-caption text-muted font-mono break-all"
            >
              {deleteTarget.workspace || t("projectNav.deleteModalNoWorkspace")}
            </div>
          </div>
          {deleteTarget.workspace && (
            <button
              type="button"
              data-testid="project-delete-open-folder"
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-line bg-panel text-caption text-ink hover:bg-paper"
              onClick={() => {
                void handleModalRevealFolder();
              }}
            >
              <Icon name="folder" size={13} className="shrink-0 text-muted" />
              <span>{t("projectNav.deleteModalOpenFolder")}</span>
            </button>
          )}
        </div>

        {!deleteTarget.archived && (
          <p className="text-caption text-faint leading-relaxed">
            {t("projectNav.deleteModalArchiveTip")}
          </p>
        )}

        {modalError && (
          <div
            role="alert"
            data-testid="project-delete-error"
            className="rounded-lg border border-danger/40 bg-danger/10 px-3 py-2 text-caption text-danger break-words"
          >
            {modalError}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          <button
            type="button"
            disabled={modalBusy !== null}
            className="px-3 py-1.5 rounded-lg border border-line text-caption text-muted hover:text-ink hover:bg-paper"
            onClick={() => {
              setDeleteTarget(null);
              setModalError(null);
            }}
          >
            {t("common.cancel")}
          </button>
          {!deleteTarget.archived && (
            <button
              type="button"
              disabled={modalBusy !== null}
              data-testid="project-delete-archive-instead"
              className="px-3 py-1.5 rounded-lg border border-line bg-paper text-caption text-ink hover:bg-panel"
              onClick={() => {
                void handleModalArchive();
              }}
            >
              {t("projectNav.deleteModalArchiveInstead")}
            </button>
          )}
          <button
            type="button"
            disabled={modalBusy !== null}
            data-testid="project-delete-confirm"
            className="px-3 py-1.5 rounded-lg bg-danger text-caption font-medium text-white hover:opacity-90 disabled:opacity-50"
            onClick={() => {
              void handleModalDelete();
            }}
          >
            {modalBusy === "delete" ? t("projectNav.deleteModalDeleting") : t("projectNav.deleteModalConfirm")}
          </button>
        </div>
      </div>
    </div>
  ) : null;

  return (
    <section data-testid="project-navigation" aria-label={t("shell.projects")}>
      <div className="flex items-center px-1.5 mb-1">
        <h2 className="flex-1 text-caption font-medium text-faint">{t("shell.projects")}</h2>
        {onCreateProject && (
          <button
            className="project-nav-tool"
            data-testid="project-new"
            aria-label={t("shell.newProject")}
            title={t("shell.newProject")}
            onClick={(event) => {
              event.currentTarget.focus({ preventScroll: true });
              onCreateProject();
            }}
          >
            <Icon name="plus" size={13} />
          </button>
        )}
      </div>
      {actionError && (
        <div
          role="alert"
          data-testid="project-action-error"
          className="mx-1.5 mb-1.5 rounded-lg border border-line bg-paper px-2.5 py-1.5 text-caption text-ink flex items-start gap-2"
        >
          <span className="min-w-0 flex-1 break-words">{actionError}</span>
          <button
            type="button"
            aria-label={t("common.dismiss")}
            className="shrink-0 text-muted hover:text-ink"
            onClick={() => setActionError(null)}
          >
            <Icon name="x" size={12} />
          </button>
        </div>
      )}
      {state === "loading" && <p className="project-nav-note">{t("common.loading")}</p>}
      {state === "error" && (
        <p role="status" className="project-nav-note">
          {t("projects.loadFailed")}{" "}
          <button type="button" className="assistant-text-button" onClick={onRefresh}>
            {t("common.retry")}
          </button>
        </p>
      )}
      {state === "ready" && !projects.length && <p className="project-nav-note">{t("projectNav.empty")}</p>}
      {state === "ready" &&
        projects.map((p) => {
          const open = !closed.has(p.id);
          const editing = editingId === p.id;
          const menuOpen = rowMenu?.id === p.id;
          // 定稿 §一（逐字）：「项目——一行一个项目；展开＝**负责人 ＋ 员工**」。
          // ⇒ 展开的子行是**人**，不是任务：**任务行不占左栏一层**（它属于"活"，在员工面／项目面里看）。
          const owner = p.members.find((m) => m.id === p.coordinatorId) || null;
          const employees = p.members.filter((m) => m.id !== p.coordinatorId);
          return (
            <div key={p.id} className="project-nav-group">
              {/* 这个人所在的项目的行：给一层很轻的底，说明"亮着的那一行在这个项目里"。 */}
              <div
                className={
                  "group project-nav-heading pr-1 rounded-lg" +
                  (sel?.projectId === p.id ? " bg-ink/[0.03]" : "")
                }
                data-testid={`project-row-${p.id}`}
                data-pinned={p.pinned ? "1" : "0"}
                onContextMenu={(event) => {
                  if (editing) return;
                  event.preventDefault();
                  setRowMenu(rowMenuFromPoint(p.id, event.clientX, event.clientY, PROJECT_MENU_HEIGHT));
                }}
              >
                {editing ? (
                  <input
                    data-testid={`project-rename-input-${p.id}`}
                    className="flex-1 min-w-0 my-1 mx-1 px-1.5 py-0.5 rounded-md bg-panel border border-accent text-caption text-ink outline-none"
                    value={editValue}
                    autoFocus
                    onClick={(event) => event.stopPropagation()}
                    onChange={(event) => setEditValue(event.target.value)}
                    onBlur={() => {
                      void commitRename(p);
                    }}
                    onKeyDown={(event) => {
                      event.stopPropagation();
                      if (event.key === "Enter") void commitRename(p);
                      else if (event.key === "Escape") setEditingId(null);
                    }}
                  />
                ) : (
                  <>
                    <button
                      type="button"
                      className="project-nav-folder"
                      aria-expanded={open}
                      onClick={() =>
                        setClosed((value) => {
                          const next = new Set(value);
                          if (open) next.add(p.id);
                          else next.delete(p.id);
                          return next;
                        })
                      }
                    >
                      <Icon name="folder" size={16} />
                      {p.pinned && (
                        <Icon
                          name="pin"
                          size={11}
                          className="text-faint shrink-0"
                        />
                      )}
                      <span className="truncate" title={menuOpen ? undefined : p.title}>
                        {p.title}
                      </span>
                      <Icon name={open ? "chevronDown" : "chevronRight"} size={12} />
                    </button>
                    <SidebarActivity running={p.runningTasks > 0} testId={`project-running-${p.id}`} />
                    {renderProjectMenu(p)}
                  </>
                )}
              </div>
              {open && (
                <div className="project-nav-children">
                  {/* 负责人行只呈现一个头像（强调色描边）和一个名称，避免重复角色标签。 */}
                  {owner && (
                    <button
                      type="button"
                      className="project-nav-member flex w-full items-center gap-2 px-1.5 py-1 rounded-lg text-left"
                      data-testid="project-owner-line"
                      data-owner-id={p.coordinatorId || ""}
                      aria-current={
                        sel?.projectId === p.id && sel?.memberId === p.coordinatorId ? "page" : undefined
                      }
                      /* 负责人行同样可点击，传入 coordinatorId 进入对应成员界面。 */
                      onClick={() => onOpen(p.id, undefined, p.coordinatorId || undefined)}
                    >
                      <span
                        className="relative grid place-items-center w-[18px] h-[18px] shrink-0 rounded-full bg-paper border border-accent text-accent"
                        aria-hidden
                        data-testid="project-owner-badge"
                      >
                        <Icon name={MEMBER_ICON} size={12} />
                      </span>
                      {owner && (
                        <span
                          className="project-nav-member-name min-w-0 flex-1 truncate text-caption text-ink"
                          title={owner.name}
                        >
                          {owner.name}
                        </span>
                      )}
                    </button>
                  )}
                  {/* 员工：**一个小头像图标（人） ＋ 一个名称**；角色不写字（留在 title 里），
                      **常驻只点一颗绿点**——一行只有一个身份。 */}
                  {employees.map((m) =>
                    ((label) => (
                      <button
                        key={m.id}
                        type="button"
                        className="project-nav-member flex w-full items-center gap-2 px-1.5 py-1 rounded-lg text-left"
                        data-testid="project-employee-line"
                        data-member-id={m.id}
                        data-resident-instance={m.isResidentInstance ? "1" : "0"}
                        aria-current={sel?.projectId === p.id && sel?.memberId === m.id ? "page" : undefined}
                        onClick={() => onOpen(p.id, undefined, m.id)}
                      >
                        <span
                          className="relative grid place-items-center w-[18px] h-[18px] shrink-0 rounded-full bg-paper border border-lineStrong text-muted"
                          aria-hidden
                          data-testid="project-employee-badge"
                        >
                          <Icon name={MEMBER_ICON} size={12} />
                          {m.tenure === "resident" && (
                            <span
                              className="absolute -right-0.5 -bottom-0.5 w-[7px] h-[7px] rounded-full bg-ok border border-paper"
                              data-testid="project-employee-resident-dot"
                            />
                          )}
                        </span>
                        <span
                          className="project-nav-member-name min-w-0 flex-1 truncate text-caption text-ink"
                          title={[m.name, m.roleLabel].filter(Boolean).join(" · ")}
                        >
                          {label.name}
                        </span>
                        {/* 角色词来自 `roles[].title`；名字与角色相同时只显示名字，否则按 `memberRoleSuffixOf` 追加 ` · 角色`。 */}
                        {label.role && (
                          <span
                            className="max-w-[45%] truncate text-caption text-muted"
                            data-testid="project-employee-role"
                          >
                            {memberRoleSuffixOf(m.name, m.roleLabel)}
                          </span>
                        )}
                      </button>
                    ))(memberLabelOf(m.name, m.roleLabel)),
                  )}
                  {!owner && !employees.length && <p className="project-nav-note">{t("projects.noMembers")}</p>}
                </div>
              )}
            </div>
          );
        })}

      {state === "ready" && archivedProjects.length > 0 && (
        <div className="mt-1.5 pt-1 border-t border-line/60">
          <button
            type="button"
            data-testid="project-archived-toggle"
            aria-expanded={showArchived}
            className="w-full flex items-center gap-1.5 px-1.5 py-1 rounded text-caption text-faint hover:text-muted"
            onClick={() => setShowArchived((value) => !value)}
          >
            <Icon name={showArchived ? "chevronDown" : "chevronRight"} size={12} className="shrink-0" />
            <span className="truncate">
              {t("projectNav.archivedSection", { count: archivedProjects.length })}
            </span>
          </button>
          {showArchived && (
            <div className="space-y-0.5 mt-0.5" data-testid="project-archived-list">
              {archivedProjects.map((p) => {
                const editing = editingId === p.id;
                const menuOpen = rowMenu?.id === p.id;
                return (
                  <div
                    key={p.id}
                    className="group project-nav-heading pr-1 rounded-lg opacity-80 hover:opacity-100"
                    data-testid={`project-archived-row-${p.id}`}
                    onContextMenu={(event) => {
                      if (editing) return;
                      event.preventDefault();
                      setRowMenu(rowMenuFromPoint(p.id, event.clientX, event.clientY, PROJECT_MENU_HEIGHT));
                    }}
                  >
                    {editing ? (
                      <input
                        data-testid={`project-rename-input-${p.id}`}
                        className="flex-1 min-w-0 my-1 mx-1 px-1.5 py-0.5 rounded-md bg-panel border border-accent text-caption text-ink outline-none"
                        value={editValue}
                        autoFocus
                        onClick={(event) => event.stopPropagation()}
                        onChange={(event) => setEditValue(event.target.value)}
                        onBlur={() => {
                          void commitRename(p);
                        }}
                        onKeyDown={(event) => {
                          event.stopPropagation();
                          if (event.key === "Enter") void commitRename(p);
                          else if (event.key === "Escape") setEditingId(null);
                        }}
                      />
                    ) : (
                      <>
                        <button
                          type="button"
                          className="project-nav-folder text-muted"
                          onClick={() => openDetailsFor(p)}
                        >
                          <Icon name="archive" size={14} className="text-faint" />
                          <span className="truncate" title={menuOpen ? undefined : p.title}>
                            {p.title}
                          </span>
                        </button>
                        {renderProjectMenu(p)}
                      </>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {deleteModal && (typeof document !== "undefined" ? createPortal(deleteModal, document.body) : deleteModal)}
    </section>
  );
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
