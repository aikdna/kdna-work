import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ownTasksOf, projectBoardOf, secondCardFormOf, taskStateOf,
         type ProjectDetailLike, type ProjectTaskLike } from "../projectBoard";
import { memberLabelOf, memberDisplayTextOf, memberRoleSuffixOf } from "../projectView";
import { RAIL_CARD_KEYS, panelCardsOf } from "../railCards";
import { usePanelDialog, usePanelNarrow } from "../usePanelDialog";
import { Icon } from "./Icon";
import { ownerDeliveryVersion } from "./ProjectOwnerDeliveries";
// **一条共用的行菜单**（W25 前置 · 第 68 回合）：员工行与会话行共用 `Sidebar.tsx` 的那一处实现。
import { RowKebab, RowMenuPanel, rowMenuFromAnchor, rowMenuFromPoint } from "./RowMenu";
import type { RailViewId } from "./RightRail";

/**
 * **员工面的面板**（Owner 22:5x 结构更正）。
 *
 * Owner 的原话：「最右侧的这个是**基础的显示区域**；员工的任务、成果等是**内容区（会话区）的面板**。」
 * 所以这一件**不占右栏**——它是内容区自己的一列：贴在这个会话列的右边缘，可以收起。
 * 右边的**共享显示区**（`RightRail`：成果／文件／判断／计划／终端／浏览器／审查）不随面改变；
 * 这个面板里的"门"点开时，才是**把那个面交给右边的显示区**（`onOpenFace` ⇒ 开右栏并聚焦那一面）。
 *
 * 卡序与词汇沿用既有那一套（`railCards.ts`）：**任务清单/他手上的活 → 产物**。
 * **"更多"不在这里**（Owner 23:1x 逐字："面板区域不需要更多——更多是在统一浏览器区域"）：
 * 那七扇门住在最右边那个所有面共享的显示区里，面板只留"这个人自己的两件事"＋一处"项目详情"。
 *
 * **Owner 23:4x（按人换内容）**：面板里放什么，取决于**这一面是谁**——
 *   · 项目负责人 ⇒ **项目员工**（一行一个人，点一下切到那个人的界面）＋ 产物；
 *   · 普通员工   ⇒ **他手上的活**（任务清单）＋ 产物。
 *   「全局看板」这件能力没有丢：它现在只在**项目那一面**（最右侧显示区的「项目」）里看。
 */

export function EmployeePanel({ detail, subject, memberId, awaitingCount = 0, onOpenResponses, onOpenFace, onOpenTask, onOpenMember,
                              onAddMember, onRenameMember, onRemoveMember, onClose, visible = true, teamOnly = false }: {
  onClose?: () => void;
  visible?: boolean;
  teamOnly?: boolean;
  detail?: ProjectDetailLike;
  subject: "coordinator" | "employee";
  memberId?: string;
  /** 当前持续交流的待回应数；不包含各 task attempt 或项目全局待办。 */
  awaitingCount?: number;
  /** 回到中央当前交流的待回应区；不切到另一个会话或右侧视图。 */
  onOpenResponses?: () => void;
  /** 点一扇门 ⇒ **交给右边的共享显示区**（App 会开右栏并聚焦那一面）。 */
  onOpenFace: (id: RailViewId | "project") => void;
  onOpenTask: (taskId: string) => void;
  /** 点名单里的某个人 ⇒ 切到**那个人的界面**（只在负责人这一面出现）。 */
  onOpenMember?: (memberId: string) => void;
  /* **D-17（Owner 2026-09-27 07:0x 裁）**：负责人面板**可以**加人／改名／删除——"整个项目还是要给真人
     一定的控制权"。三条都走 **W3 已有的后端路由**（语义照旧：删除＝软删归档；有活在跑 ⇒ 4xx＋原因；
     删后写明未完成归属；修改＝部分更新）；**拒绝时把后端那句话原样显示**（D-16：用户发起的动作
     不许"点了没反应"）。三个回调都由 App 注入；返回 `{ok,error}` 供这里显示。 */
  /** 加人（名字＋岗位）。 */
  onAddMember?: (name: string, roleId: string) => Promise<{ ok: boolean; error?: string }>;
  /** 改名（**部分更新**：只改名字）。 */
  onRenameMember?: (memberId: string, name: string) => Promise<{ ok: boolean; error?: string }>;
  /** 移除（**软删＝归档**；二次确认后才调用）。
   *  `unassigned_tasks`＝后端在**同一个响应**里回的"他名下未完成的活**改判为未指派**"（W3 语义：
   *  **不许静默丢**）；`agent`＝被移出的那个人（响应里本来就有）。
   *  **第 18 回合**：这条事实**要写在屏上**（B③ 的第三条），不只是锚点。 */
  onRemoveMember?: (memberId: string) => Promise<{
    ok: boolean; error?: string;
    agent?: { id: string; name: string };
    unassigned_tasks?: { id: string; title: string }[];
  }>;
}) {
  const { t } = useTranslation();
  const progress = projectBoardOf(subject === "employee" && detail
    ? {...detail, project:{...detail.project, tasks:ownTasksOf(detail,memberId)}} : detail);
  const drafts=subject==="coordinator"&&detail?.assistant_managed===false?detail.owner_deliveries:undefined;
  const pendingDrafts=drafts?.filter(row=>row.status==="pending")||[];
  const otherDecisions=detail?.needs_you?.filter(item=>item.kind!=="owner-delivery")||[];
  const panelRef = useRef<HTMLElement>(null);
  const narrow = usePanelNarrow(panelRef, ".employee-chat", 800, visible);
  usePanelDialog(panelRef, narrow && visible, "employee-overview", () => onClose?.());
  // D-17 的本地状态：加人表单／改名中的那一行／删除二次确认／进行中／**后端那句拒绝原因**（D-16 要给人看）。
  const [adding, setAdding] = useState(false);
  const [addName, setAddName] = useState("");
  const [addRole, setAddRole] = useState("");
  const [renameId, setRenameId] = useState<string | null>(null);
  const [renameText, setRenameText] = useState("");
  const [confirmRemove, setConfirmRemove] = useState<string | null>(null);
  const [memberBusy, setMemberBusy] = useState(false);
  const [memberError, setMemberError] = useState("");
  /** **F-17／F-18（Owner 2026-09-27）**：员工行的 **⋮ 菜单**——`⋮`（hover 才显）与**右键**打开的是
   *  **同一份状态**（同一个菜单，不是两套）。坐标取自那颗 `⋮`，右键时取自指针。 */
  const [memberMenu, setMemberMenu] = useState<{ id: string; top: number; left: number } | null>(null);
  useEffect(() => { if (!visible) setMemberMenu(null); }, [visible]);
  // **第 17 回合（2026-09-27）**：这三个动作共用一个错误位（`member-write-error`），
  // 但"是哪个动作失败的"要**程序可读**（窗内实测就是靠这个才分得清"加人缺岗位"与"删人被打回"）。
  const [memberErrorAction, setMemberErrorAction] = useState<"" | "add" | "rename" | "remove">("");
  /** **B③「删后归属」**（`null`＝还没删过／这次没有要交代的归属；`[]`＝删了但名下没有未完成的活）。
   *  它是**后端同一个响应**里回来的事实（W3：`unassigned_tasks`）——第 18 回合起**写在屏上**。 */
  const [removedUnassigned, setRemovedUnassigned] = useState<{ id: string; title: string }[] | null>(null);
  /** 被移出的那个人（响应里的 `agent.name`）——归属那句要说清"**是谁**的活变成了无主"。 */
  const [removedWho, setRemovedWho] = useState("");
  const roles = detail?.project?.roles || [];
  // 面板只留"这个人自己的"两张卡；`more` 归统一显示区（见文件头注）。
  // **F-10／V run95**：过滤收进 `railCards.panelCardsOf`（唯一一处）——**两个主题都给「任务」卡**
  // （负责人＝看板／员工＝他手上的活，形态由 `secondCardFormOf` 决定）⇒ 屏上点得到看板。
  const cards = panelCardsOf({ awaiting: awaitingCount, hasDetail: !!detail, subject });
  /** 名单＝这个项目里**除他以外**的人（他自己就是这一面，不必在名单里再出现一次）。 */
  const team = (detail?.members || []).filter((person) => person.id !== memberId);
  const selectedMember = (detail?.members || []).find((person) => person.id === memberId);
  // The lead owns the project summary; employee counts remain personal.
  const artifactCount = subject === "coordinator" ? detail?.project?.artifacts?.length
    : selectedMember ? selectedMember.artifacts ?? 0 : undefined;
  // D-17 的三个动作都走**同一个**收尾：成功才清状态；失败就把**后端那句话**留在 `memberError` 里给屏上看。
  const run = async (action: "add" | "rename" | "remove",
                     fn: () => Promise<{ ok: boolean; error?: string; agent?: { id: string; name: string };
                                         unassigned_tasks?: { id: string; title: string }[] }>,
                     onOk?: () => void) => {
    if (memberBusy) return { ok: false };
    setMemberBusy(true); setMemberError(""); setMemberErrorAction(action);
    const result = await fn();
    setMemberBusy(false);
    if (!result.ok) { setMemberError(String(result.error || "")); return result; }
    onOk?.();
    return result;
  };
  const submitAdd = async () => {
    if (!onAddMember) return;
    await run("add", () => onAddMember(addName.trim(), addRole),
      () => { setAdding(false); setAddName(""); setAddRole(""); });
  };
  const submitRename = (id: string) => {
    if (!onRenameMember) return;
    void run("rename", () => onRenameMember(id, renameText.trim()), () => setRenameId(null));
  };
  const submitRemove = async (id: string) => {
    if (!onRemoveMember) return;
    setRemovedUnassigned(null); setRemovedWho("");
    const result = await run("remove", () => onRemoveMember(id), () => setConfirmRemove(null));
    // **B③（第 18 回合：屏上要写出来）**：软删成功 ⇒ 把后端那句"未完成的活改判为未指派"的**清单**
    // 与**是谁**一起留在这一屏上（同一个响应里的既有事实，不另查一次）。
    if (result.ok) { setRemovedUnassigned(result.unassigned_tasks || []); setRemovedWho(result.agent?.name || ""); }
  };
  const teamManagement = subject === "coordinator" && (
          <details className="employee-team-controls"><summary>{t("projectHome.overviewControls")}</summary><section className="rail-card" data-testid="employee-panel-card-members"
                   /* **B③（第 17 回合）**：软删**成功后**那条"未完成的活改判为未指派"的读数——
                      挂在**既有**的名单卡上（**不新增元素、不新增文案**；可见那一行等 Owner 批）。
                      `null` ⇒ 还没删过；`0` ⇒ 删了但名下没有未完成的活。 */
                   data-remove-unassigned-count={removedUnassigned ? String(removedUnassigned.length) : undefined}
                   data-remove-unassigned={removedUnassigned && removedUnassigned.length
                     ? removedUnassigned.map((task) => task.title).join("|") : undefined}>
            <h3 className="rail-card-title">{t("employeeView.membersTitle")}</h3>
            {team.length === 0 ? (
              <p className="rail-muted" data-testid="employee-panel-members-empty">{t("employeeView.membersEmpty")}</p>
            ) : (
              <div className="rail-task-list" data-testid="employee-panel-members">
                {team.map((person) => (
                  <div key={person.id} className="rail-task-row group" data-testid={`panel-member-row-${person.id}`}
                       data-member-id={person.id}
                       /* **F-18（Owner 2026-09-27）**：**右键 ＝ 同一个菜单**（与那颗 ⋮ 打开的是同一份状态；
                          全仓原来 `onContextMenu` 计数＝**0**，这是第一处，且**不是第二套菜单**）。 */
                       onContextMenu={(event) => {
                         event.preventDefault();
                         setMemberMenu(rowMenuFromPoint(person.id, event.clientX, event.clientY));
                       }}>
                    <button
                      type="button"
                      className="flex items-center gap-2 min-w-0 flex-1 text-left"
                      data-testid={`panel-member-${person.id}`}
                      title={t("employeeView.membersOpenHint")}
                      onClick={() => onOpenMember?.(person.id)}
                    >
                      <span className="grid place-items-center w-[18px] h-[18px] shrink-0 rounded-full bg-paper border border-line text-muted" aria-hidden>
                        <Icon name="person" size={11} />
                      </span>
                      {/* **Owner 2026-09-27（F-13／F-14／F-15）**：角色词只认 `roles[].title`（＝`role_title`）；
                          名字与角色**逐字相同 ⇒ 只显示名字**（这一格空着），否则 `· 角色`（灰字那一格）。 */}
                      <span className="rail-task-title" title={person.name}>{memberLabelOf(person.name, person.role_title).name}</span>
                      {/* **F-29**：分隔符由 `projectView.memberRoleSuffixOf` **唯一**吐出（` · `）——
                          这里不再自己拼（原来拼成 `· 角色` 且与另一处 `名字 · 角色` 不一致）。 */}
                      <span className="rail-task-status">{memberRoleSuffixOf(person.name, person.role_title)}</span>
                      {/* **F-17（Owner 2026-09-27）**：**hover 简介卡**（只读）——名字 · 角色、他的职责、
                          他手上几件活；**都取既有字段与既有词条**，机器词（`*_id`／JSON）不进这里。 */}
                      <span className="member-hover-card" data-testid={`member-card-${person.id}`} aria-hidden>
                        <span className="member-hover-card-name">{memberDisplayTextOf(person.name, person.role_title)}</span>
                        <span className="member-hover-card-duty">
                          {t(person.role === "coordinator" || person.kind === "coordinator"
                            ? "employeeView.dutyCoordinator" : "employeeView.dutyMember")}
                        </span>
                        <span className="member-hover-card-holds">
                          {t("employeeView.whatHeHolds")}：{person.progress?.total ?? 0}
                        </span>
                      </span>
                    </button>
                    {/* **F-17（Owner 2026-09-27，抄 `Sidebar.tsx:583-650` 那套）**：行内**只留 1 个常显动作**
                        （＝点这一行打开他的人那一面）；**改名／删除收进 hover 才出现的 ⋮**；
                        删除仍在菜单里**二次确认**；**右键打开的是同一个菜单**（见上面 `onContextMenu`）。
                        ⚠️ 键盘可达性不许退化：`⋮` 是真按钮（`aria-haspopup="menu"`），菜单项也是真按钮
                        ⇒ Tab 到 `⋮`、Enter/Space 打开、再 Tab 进菜单项（原来那两个常显按钮也是 Tab 能到的）。 */}
                    {/* **W25 员工级「已暂停」徽标**（Owner 16:3x 已批形状 · 第 69 回合）：
                        读的就是这一行那个人**在本项目**的 `assignment.status`（＝`person.status`），
                        词条复用既有的 `projects.statePaused`——**一个状态只有一个说法**。 */}
                    {person.status === "paused" && (
                      <span className="shrink-0 rounded px-1 text-caption font-semibold text-ink bg-faint/30"
                            data-testid={`panel-member-paused-badge-${person.id}`}
                            title={t("projects.statePaused")}>
                        {t("projects.statePaused")}
                      </span>
                    )}
                    {/* **同一条共用的行菜单**（W25 前置 · 第 68 回合）：那颗 `⋮` 与那个面板都来自
                        `./RowMenu`——与 `Sidebar.tsx` 的会话行是**同一处实现**，不是第二套。 */}
                    <RowKebab
                      open={memberMenu?.id === person.id}
                      label={`${t("shell.sessionActions")} ${person.name}`}
                      testId={`member-menu-${person.id}`}
                      onToggle={() => setMemberMenu(null)}
                      onOpenAt={(anchor) => setMemberMenu(rowMenuFromAnchor(person.id, anchor))}
                    >
                      {memberMenu?.id === person.id && (
                        <RowMenuPanel top={memberMenu.top} left={memberMenu.left}
                                      testId={`member-menu-panel-${person.id}`}
                                      onClose={() => setMemberMenu(null)}>
                          <button type="button" role="menuitem" data-testid={`member-rename-${person.id}`}
                                  className="w-full flex items-center gap-2 px-2.5 py-1.5 text-caption text-left text-ink hover:bg-paper"
                                  aria-label={`${t("shell.rename")} ${person.name}`}
                                  onClick={() => { setMemberMenu(null); setRenameId(person.id); setRenameText(person.name); setMemberError(""); }}>
                            <Icon name="pencil" size={13} className="shrink-0" />
                            <span className="flex-1">{t("shell.rename")}</span>
                          </button>
                          <div className="h-px bg-line my-1 mx-2" />
                          {confirmRemove === person.id ? (
                            <button type="button" role="menuitem" data-testid={`member-remove-confirm-${person.id}`}
                                    className="w-full flex items-center gap-2 px-2.5 py-1.5 text-caption text-left font-medium text-danger hover:bg-paper"
                                    aria-label={`${t("shell.deleteQ")} ${person.name} ${t("common.yes")}`}
                                    disabled={memberBusy} onClick={() => { setMemberMenu(null); void submitRemove(person.id); }}>
                              <Icon name="trash" size={13} className="shrink-0" />
                              <span className="flex-1">{t("shell.deleteQ")}</span>
                            </button>
                          ) : (
                            <button type="button" role="menuitem" data-testid={`member-remove-${person.id}`}
                                    className="w-full flex items-center gap-2 px-2.5 py-1.5 text-caption text-left text-danger hover:bg-paper"
                                    aria-label={`${t("common.delete")} ${person.name}`}
                                    onClick={() => { setConfirmRemove(person.id); setMemberError(""); }}>
                              <Icon name="trash" size={13} className="shrink-0" />
                              <span className="flex-1">{t("common.delete")}</span>
                            </button>
                          )}
                        </RowMenuPanel>
                      )}
                    </RowKebab>
                    {/* 改名那一行（行内输入）照旧：菜单里的「重命名」把这一行切成输入态。 */}
                    {renameId === person.id && (
                      <span className="flex items-center gap-1 shrink-0">
                        {/* **第 17 回合（2026-09-27）**：行内控件的**无障碍名必须带这一行是谁**——
                            窗里就是靠"重命名／删除"两串同名按钮把**另一位成员**一起误改了（`aria-label`
                            是给辅助技术与"按名字定位"用的程序可读名，**可见文案一字不动**）。 */}
                        <input aria-label={`${t("roster.createName")} ${person.name}`} data-testid={`member-rename-input-${person.id}`}
                               value={renameText} onChange={(e) => setRenameText(e.target.value)}
                               className="w-[92px] min-w-0 rounded border border-line bg-panel px-1 text-caption" />
                        <button type="button" className="assistant-text-button" data-testid={`member-rename-save-${person.id}`}
                                aria-label={`${t("common.save")} ${person.name}`}
                                disabled={memberBusy} onClick={() => submitRename(person.id)}>{t("common.save")}</button>
                        <button type="button" className="assistant-text-button"
                                aria-label={`${t("common.cancel")} ${person.name}`}
                                onClick={() => { setRenameId(null); setMemberError(""); }}>{t("common.cancel")}</button>
                      </span>
                    )}
                  </div>
                ))}
              </div>
            )}
            {/* **B③ 第三条（2026-09-27 第 18 回合）**：软删**成功**后，他名下**未完成的活**去哪了
                要**写在屏上**（数据侧本来就有：DELETE 响应里的 `unassigned_tasks`；run85 实测屏上缺这一句）。
                **零新词条**：只拼**既有**两处字面——`projectDetail.unassigned`（看板／任务行上"无主的活"用的
                同一个词）＋ `projects.statusEnded`（归档成员在概览里的状态词），再加后端给的那串任务名。
                没有未完成的活 ⇒ **不写这一句**（不编、不留空壳）。 */}
            {removedUnassigned && removedUnassigned.length > 0 && (
              <p className="rail-muted" data-testid="member-removed-unassigned">
                {t("projectDetail.unassigned")}：{removedUnassigned.map((task) => task.title).join("、")}
                {removedWho ? `（${removedWho}${t("projects.statusEnded")}）` : ""}
              </p>
            )}
            {/* 加人：名字 ＋ 岗位（岗位来自这份载荷的 `project.roles`）。 */}
            {onAddMember && (adding ? (
              <div className="mt-1 flex flex-col gap-1" data-testid="member-add-form">
                <input aria-label={t("roster.createName")} data-testid="member-add-name" value={addName}
                       placeholder={t("roster.createName")} onChange={(e) => setAddName(e.target.value)}
                       className="rounded border border-line bg-panel px-1.5 py-1 text-caption" />
                <select aria-label={t("projects.promoteRoles")} data-testid="member-add-role" value={addRole}
                        onChange={(e) => setAddRole(e.target.value)}
                        className="rounded border border-line bg-panel px-1.5 py-1 text-caption">
                  <option value="">{t("projects.promoteRoles")}</option>
                  {roles.map((role) => <option key={role.id} value={role.id}>{role.title || role.id}</option>)}
                </select>
                <span className="flex items-center gap-1">
                  <button type="button" className="assistant-text-button" data-testid="member-add-submit"
                          disabled={memberBusy} onClick={() => void submitAdd()}>{t("roster.createSubmit")}</button>
                  <button type="button" className="assistant-text-button"
                          onClick={() => { setAdding(false); setMemberError(""); }}>{t("common.cancel")}</button>
                </span>
              </div>
            ) : (
              <button type="button" className="assistant-text-button mt-1" data-testid="member-add-open"
                      onClick={() => { setAdding(true); setMemberError(""); }}>＋ {t("common.add")}</button>
            ))}
            {/* **D-16**：用户发起的动作失败 ⇒ **屏上如实显示后端那句原因**（后端没给原因就不编）。 */}
            {/* **第 17 回合**：同一个错误位服务三个动作 ⇒ 挂上"**是哪个动作失败的**"，程序可读
                （`add`／`rename`／`remove`；可见文案仍只有后端那句原因）。 */}
            {memberError && <p role="alert" className="rail-muted" data-testid="member-write-error"
                               data-member-action={memberErrorAction || undefined}>{memberError}</p>}
          </section></details>
        );
  if (teamOnly) return teamManagement;
  return (
    <aside hidden={!visible} ref={panelRef} tabIndex={-1} role={narrow ? "dialog" : undefined} aria-modal={narrow && visible ? true : undefined} className="employee-panel" data-testid="employee-panel" aria-label={t("employeeView.panelTitle")}>
      {narrow && <>
        <button type="button" className="employee-summary-backdrop" tabIndex={-1}
          aria-label={t("common.close")} onClick={() => onClose?.()} />
        <div className="employee-sheet-heading"><strong>{t("employeeView.summary")}</strong>
          <button type="button" aria-label={t("common.close")} onClick={() => onClose?.()}><Icon name="x" size={16}/></button>
        </div>
      </>}
      {/* **这块面板不自己带抬头**（Owner 23:2x："还出现重复的它的面板"）：开合它的那颗钮
          在上面的控件簇里（会话页的"概览"就是那么用的）。再挂一行标题＋一颗收起钮，
          等于同一个东西在两处各说一遍。 */}
      <div className="employee-panel-cards" data-testid="employee-panel-cards">
        {/* **项目详情＝负责人的第一条**（Owner 23:2x：只有项目负责人这一面才有；普通项目员工不显示），
            点它 ⇒ 详情显示在**最右边那个显示区里**（不另开一整页、也不吊在面板底部）。 */}
        {subject === "coordinator" && (
          <button className="employee-panel-row" data-testid="rail-door-project" onClick={event=>{event.currentTarget.focus({preventScroll:true});onOpenFace("project");}}>
            <Icon name="sliders" size={14} className="rail-door-icon" />
            <span className="rail-door-name">{t("projectHome.title")}</span>
            <Icon name="chevronRight" size={12} className="rail-door-icon" />
          </button>
        )}
        {subject==="coordinator"&&detail?.project?.goal&&<p className="rail-muted employee-project-goal">{detail.project.goal}</p>}
        {subject==="coordinator"&&(!!pendingDrafts.length||!!otherDecisions.length)&&<section className="rail-card">
          <h3 className="rail-card-title">{t("projectHome.decisions")}</h3>
          {pendingDrafts.map(row=><button type="button" className="rail-task-row" key={row.artifact_id}
            onClick={event=>{event.currentTarget.focus({preventScroll:true});onOpenTask(row.task_id);}}>
            <span className="rail-task-title">{row.name} · {t(...ownerDeliveryVersion(row))}</span>
            <span className="rail-task-status">{[row.author_name,row.review.reviewer_name,t(`projectDelivery.check.${row.review.status}`)].filter(Boolean).join(" · ")}</span>
          </button>)}
          {otherDecisions.map(item=><p className="rail-muted" key={`${item.kind}:${item.id}`}>{item.text}</p>)}
        </section>}
        {/* **负责人的第二张卡＝项目员工**（Owner 23:4x）：一行一个人，点名字切到他的界面。
            **D-17（Owner 2026-09-27 07:0x 裁）：加人／改名／删除——可以加**（"整个项目还是要给真人一定的
            控制权"）。三条都走 **W3 已有的后端路由**，语义照旧（删除＝**软删归档**；有活在跑 ⇒ 4xx＋原因；
            删后写明未完成归属；修改＝**部分更新**）；文案**全部复用既有词条**（零新字面）。 */}
        {teamManagement}
        {cards.map((card) => (
          <section key={card} className="rail-card" data-testid={`employee-panel-card-${card}`}
                   /* 负责人显示项目登记数；员工显示本人登记数。 */
                   data-artifacts={card === "artifacts" && artifactCount !== undefined ? String(artifactCount) : undefined}>
            <h3 className="rail-card-title">
              {card === "tasks" && detail && subject === "employee"
                ? t("employeeView.whatHeHolds")
                : t(RAIL_CARD_KEYS[card])}
            </h3>
            {card === "tasks" && detail ? (
              subject === "employee"
                /* 员工＝**他手上的活**（与左边那张员工卡读同一份过滤 `ownTasksOf`，两边不会互相矛盾）。 */
                ? <OwnTasksCard detail={detail} memberId={memberId} onOpenTask={onOpenTask} />
                : <><p className="rail-muted">{t(drafts?"projects.boardSummaryReported":"projects.boardSummary",{
                  total:progress.total,running:progress.running,awaiting:progress.awaiting,queued:progress.queued,
                })}</p><details className="employee-work-record-details"><summary>{t("projectHome.plan")}</summary><ProjectBoard subject={subject} detail={detail} onOpenTask={onOpenTask}/></details></>
            ) : card === "progress" ? (
              /* The employee's progress has the same scope as their current task list. */
              <p className="rail-muted" data-testid="employee-panel-project-progress">
                {t("projects.boardSummary", {
                  total: progress.total, running: progress.running,
                  awaiting: progress.awaiting, queued: progress.queued,
                })}
              </p>
            ) : (
              card === "awaiting" ? (
                <><p className="rail-muted" data-testid="rail-card-empty-awaiting">{t("rail.cardAwaitingHint", { count: awaitingCount })}</p>
                  {onOpenResponses&&<button type="button" className="assistant-text-button" data-testid="employee-panel-open-responses"
                    onClick={()=>onOpenResponses()}>{t("assistantDesk.openResponse")}</button>}
                </>
              ) : (
                /* 「成果」那一面住在**统一显示区**里；这一行只是把它叫过来（点一下 ⇒ 右边打开）。
                   面板手里没有产物清单 ⇒ **不写"还没有产物"**（那是没依据的断言）。 */
                <button className="rail-door" data-testid="rail-door-artifacts" onClick={event=>{event.currentTarget.focus({preventScroll:true});onOpenFace("artifacts");}}>
                  <Icon name="file" size={15} className="rail-door-icon" />
                  <span className="rail-door-name">{t("rail.tab_artifacts")}</span>
                  {artifactCount !== undefined && (
                    <span className="rail-tab-count" data-testid="rail-door-artifacts-count">
                      {artifactCount}
                    </span>
                  )}
                  <Icon name="chevronRight" size={12} className="rail-door-icon" />
                </button>
              )
            )}
          </section>
        ))}
      </div>
    </aside>
  );
}

/**
 * 员工面板的第二张卡（员工形态）：**他手上的活**。
 *
 * 与负责人那张看板**互斥**（`secondCardFormOf`）；过滤只有一处（`projectBoard.ownTasksOf`），
 * 与左边那张员工卡读同一份数据 —— 两边说"他手上没有活"时，说的是同一件事。
 */
export function OwnTasksCard({ detail, memberId, onOpenTask }: {
  detail: ProjectDetailLike;
  memberId: string | undefined;
  onOpenTask: (taskId: string) => void;
}) {
  const { t } = useTranslation();
  const tasks = ownTasksOf(detail, memberId);
  if (!tasks.length) {
    return <p className="rail-muted" data-testid="rail-own-tasks-empty">{t("employeeView.noTasks")}</p>;
  }
  return (
    <div className="rail-task-list" data-testid="rail-own-tasks">
      {tasks.map((task) => (
        /* **F-11（Owner 2026-09-27）**：整行原本就是一个 `<button>` ⇒ 里面塞不进 `<details>`
           ⇒ 改成 **`div` ＋ 原来的可点按钮 ＋（中断时）一个"执行记录"折叠**（结构变了、可点性不变）。 */
        <div key={task.id} className="rail-task-row-wrap" data-testid={`own-task-wrap-${task.id}`}>
          <button
            type="button"
            className="rail-task-row"
            data-testid={`own-task-${task.id}`}
            onClick={event=>{event.currentTarget.focus({preventScroll:true});onOpenTask(task.id);}}
          >
            <span className={`board-dot is-${task.status || "queued"}`} aria-hidden="true" />
            <span className="rail-task-title" title={task.title}>{task.title}</span>
            {/* **F-12（2026-09-27）**：这一格与卡片**同一处推导**（`projectBoard.taskStateOf`）——
                被前件挡着就说它在**等谁**，否则就是它自己的状态词；卡片那边不再另判一遍。 */}
            <span className="rail-task-status" data-waiting-on={taskStateOf(detail, task).waitingOn?.id}>
              {taskStateOf(detail, task).waitingOn
                ? t("employeeView.waitingOn", { task: taskStateOf(detail, task).waitingOn!.title })
                : t(`projectNav.${task.status || "queued"}`, { defaultValue: task.status || "" })}
            </span>
          </button>
          {task.status === "interrupted" && <TaskReasonFold task={task} />}
        </div>
      ))}
    </div>
  );
}

/**
 * **中断原因入口（F-11，Owner 2026-09-27）**：`已中断` 那三个字旁边给一个**默认收起**的折叠。
 *
 * 原因来源是**现成的**：`coworker/projects/service.py:1815-1830` 的 `finish_execution(…, status, reason)`
 * 把原因写进**这次尝试那一条 run**（`:1823 task.runs[-1].update(…, reason=reason)`），客户端
 * `api.ts` 的 `ProjectTaskRun.reason` 已类型化、`tasks[].runs[]` 就在详情载荷里 ⇒ **不新增字段/接口**。
 *
 * 纪律：**人话原因**在折叠里；**机器词（`status`／`session_id`）也只在这个折叠里**——折叠之外那一行
 * 仍然只有「已中断」（既有词条）。折叠标题**复用既有词条** `projectDetail.attempts`（「执行记录」）。
 */
function TaskReasonFold({ task }: { task: ProjectTaskLike }) {
  const { t } = useTranslation();
  const last = [...(task.runs || [])].reverse()[0];
  const reason = String(last?.reason || "");
  const machine = [last?.status, last?.session_id].filter(Boolean).join(" · ");
  return (
    <details className="rail-task-reason" data-testid={`task-reason-${task.id}`}>
      <summary className="rail-muted">{t("projectDetail.attempts")}</summary>
      {reason && <p className="rail-muted" data-testid={`task-reason-text-${task.id}`}>{reason}</p>}
      {machine && <p className="rail-muted" data-testid={`task-reason-machine-${task.id}`}>{machine}</p>}
    </details>
  );
}

/**
 * 负责人形态的第二张卡：**全局看板**（定稿 §11.2 / 规格 §1.14）。
 *
 * · **只有"负责人（总指挥）"**拿到这个形态（`secondCardFormOf()`）；员工是"他手上的活"（互斥）；
 * · **不铺细节**：过程与产物在左边那条流与共享显示区里；**点一行 ⇒ 切左边**。
 */
export function ProjectBoard({ subject, detail, onOpenTask }: {
  subject: "coordinator" | "employee" | undefined;
  detail: ProjectDetailLike | undefined;
  onOpenTask: (taskId: string) => void;
}) {
  const { t } = useTranslation();
  if (secondCardFormOf(subject) !== "board") return null;
  const data = projectBoardOf(detail);
  const drafts=detail?.assistant_managed===false?detail.owner_deliveries:undefined;
  return (
    <section className="project-board" data-testid="project-board" aria-label={t("projects.boardTitle")}>
      <p className="project-board-summary" data-testid="board-summary">
        {t(drafts?"projects.boardSummaryReported":"projects.boardSummary", { total: data.total, running: data.running, awaiting: data.awaiting, queued: data.queued })}
      </p>
      {data.rows.map((row) => (
        /* **F-11**：看板行同理——原来整行是 `<button>`，现在是 `div` ＋ 可点按钮 ＋（中断时）折叠。 */
        <div key={row.id} className="project-board-row-wrap" data-testid={`board-row-wrap-${row.id}`}>
        <button
          type="button"
          className="project-board-row"
          data-testid={`board-row-${row.id}`}
          onClick={event=>{event.currentTarget.focus({preventScroll:true});onOpenTask(row.id);}}
        >
          <span className={`board-dot is-${row.status}`} aria-hidden="true" />
          {/* 一件活＝两行：上面标题，下面三个事实（负责人／状态／产物数）。 */}
          <span className="board-row-body">
            <span className="board-name" title={row.title}>{row.title}{(() => {
              const draft=drafts?.find(draft=>draft.task_id===row.id&&draft.revision_number>0);
              return draft?` · ${t(...ownerDeliveryVersion(draft))}`:"";
            })()}</span>
            <span className="board-meta">
              {/* **Owner 2026-09-27（F-13／F-14／F-15）**：看板行也走同一条显示规则——
                  角色词只认 `roles[].title`；**名字与角色逐字相同就只显示名字**，否则 `名字 · 角色`。 */}
              <span className="board-owner" data-testid={`board-owner-${row.id}`}>
                {row.owner
                  ? memberDisplayTextOf(row.owner, row.ownerRole)
                  : t("projectDetail.unassigned")}
              </span>
              {/* **负责人一眼读出"在等谁"（Owner Q2＝甲）**：被前件挡着的行写「等待〈前件〉完成」，
                  不写成笼统的"待开始"（谁在做什么／在等谁／谁完成，都在同一行的三个事实上）。 */}
              {/* **F-12**：状态与卡片**同一处推导**（`projectBoard.taskStateOf`），这里不再自己判一遍。 */}
              <span className="board-status"
                    data-waiting-on={taskStateOf(detail, { id: row.id, title: row.title, status: row.status }).waitingOn?.id}>
                {taskStateOf(detail, { id: row.id, title: row.title, status: row.status }).waitingOn
                  ? t("employeeView.waitingOn", { task: taskStateOf(detail, { id: row.id, title: row.title, status: row.status }).waitingOn!.title })
                  : t(drafts&&row.status==="reported"?"projectDelivery.reported":`projectNav.${row.status}`, { defaultValue: row.status })}
              </span>
              <span className="board-artifacts" data-testid={`board-artifacts-${row.id}`}>{t("projects.memberArtifacts", { count: row.artifacts })}</span>
            </span>
          </span>
        </button>
        {row.status === "interrupted" && (
          <TaskReasonFold task={(detail?.project?.tasks || []).find((t) => t.id === row.id) || { id: row.id, title: row.title }} />
        )}
        </div>
      ))}
      {!data.rows.length && <p className="project-board-empty">{t("projectNav.noTasks")}</p>}
    </section>
  );
}
