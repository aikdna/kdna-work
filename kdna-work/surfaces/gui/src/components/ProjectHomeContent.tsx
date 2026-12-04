import { useTranslation } from "react-i18next";
import type {
  ProjectArtifactRecord,
  ProjectDetail,
  ProjectNeedsYou,
  ProjectOwnerDelivery,
  ProjectOwnerDeliveryDecision,
  ProjectTaskDetail,
} from "../api";
import type { DeliverableDecisionResult, DeliverableStack } from "../api/projectDeliverables";
import { projectArtifactsOf } from "../projectArtifacts";
import { projectLifecycleOf, projectStateKeyOf, projectStateOf, taskStateOf } from "../projectBoard";
import { Icon } from "./Icon";
import { Markdown } from "./Markdown";
import { ProjectAuthorityControl } from "./ProjectAuthorityControl";
import { ProjectBoundedWorkControl } from "./BoundedWorkControl";
import { ProjectContractSection } from "./ProjectContractSection";
import { ProjectOwnerDeliveries, ownerDeliveryVersion, registeredOwnerArtifact } from "./ProjectOwnerDeliveries";

export type ProjectHomeSection = "overview" | "team" | "plan" | "artifacts" | "settings";
export const PROJECT_HOME_SECTIONS: ProjectHomeSection[] = [
  "overview",
  "team",
  "plan",
  "artifacts",
  "settings",
];

/**
 * Filter superseded and already-decided owner-delivery items out of `needs_you` so the
 * owner only sees genuine active items requiring a decision.
 */
export function activeProjectNeedsOf(data: ProjectDetail): ProjectNeedsYou[] {
  const drafts = data.owner_deliveries;
  if (!drafts?.length) return data.needs_you || [];
  const draftById = new Map<string, ProjectOwnerDelivery>();
  for (const row of drafts) {
    draftById.set(row.artifact_id, row);
  }
  return (data.needs_you || []).filter((item) => {
    if (item.kind !== "owner-delivery") return true;
    const matched = draftById.get(item.id);
    if (!matched) return true;
    return matched.status === "pending" && !matched.decision;
  });
}

export function projectHomeStateKey(data: ProjectDetail): string {
  const state = projectStateOf(data.project);
  const drafts = data.owner_deliveries;
  if ((state !== "awaiting" && state !== "settled") || !drafts?.length)
    return projectStateKeyOf(state);
  if (drafts.some((row) => row.status === "pending")) return "projectDelivery.pendingHeading";
  if (drafts.some((row) => row.status === "awaiting_review"))
    return "projectDelivery.checkingHeading";
  return drafts.some((row) => row.decision)
    ? "projectDelivery.decidedHeading"
    : "projectDelivery.reported";
}

export function deliveryTaskStatusKey(
  task: ProjectTaskDetail,
  drafts: ProjectOwnerDelivery[] | undefined,
): string {
  if (task.status !== "reported" || !drafts) return `projectNav.${task.status}`;
  if (task.followup?.kind === "review") return "projectDelivery.reviewReported";
  const attempt = task.source_attempt || task.report?.evidence?.session_id;
  const versions = drafts.filter((row) => row.task_id === task.id && row.attempt === attempt);
  if (versions.some((row) => row.status === "pending")) return "projectDelivery.status.pending";
  if (versions.length && versions.every((row) => row.status === versions[0].status))
    return `projectDelivery.status.${versions[0].status}`;
  return "projectDelivery.reported";
}

export function ProjectHomeContent({
  data,
  section,
  deliverableStacks,
  onTask,
  onMember,
  onArtifact,
  onDraft,
  onReview,
  onNavigate,
  onTogglePause,
  onDecision,
  onDeliverableDecision,
  busy,
  readOnly = false,
}: {
  data: ProjectDetail;
  section: ProjectHomeSection;
  deliverableStacks?: DeliverableStack[];
  onTask: (id: string) => void;
  onMember?: (id: string) => void;
  onArtifact: (artifact: ProjectArtifactRecord) => void;
  onTogglePause: () => void;
  busy: boolean;
  readOnly?: boolean;
  onDraft?: (row: ProjectOwnerDelivery) => void;
  onReview?: (row: ProjectOwnerDelivery) => void;
  onNavigate?: (section: ProjectHomeSection) => void;
  onDecision: (
    projectId: string,
    row: ProjectOwnerDelivery,
    receipt: ProjectOwnerDeliveryDecision,
  ) => void;
  onDeliverableDecision?: (result: DeliverableDecisionResult) => void;
}) {
  const { t } = useTranslation();
  const { project } = data;
  const lifecycle = projectLifecycleOf(project);
  const artifacts = projectArtifactsOf(data);
  const drafts = data.owner_deliveries;
  const attentionDrafts =
    drafts?.filter((row) => !["superseded", "recorded"].includes(row.status)) || [];
  const pending = attentionDrafts.filter((row) => row.status === "pending").length;
  // Pass all drafts to ProjectOwnerDeliveries, which cleanly keeps active drafts up front
  // and folds superseded/recorded historical drafts into a collapsed-by-default stack.
  const overviewDrafts = drafts || [];
  const otherNeeds = activeProjectNeedsOf(data).filter((item) => item.kind !== "owner-delivery");
  const panel = !!onNavigate;
  const showDrafts = panel ? !!(drafts?.length || deliverableStacks?.length) : !!(data.assistant_managed && drafts?.length);
  const draftRecords = panel && showDrafts ? new Set(drafts?.flatMap(row => {
    const record = registeredOwnerArtifact(data, row);
    return record ? [record.id] : [];
  })) : new Set<string>();
  const registeredFiles = project.artifacts.flatMap((record, index) =>
    draftRecords.has(record.id) ? [] : [{ record, artifact: artifacts[index] }]);
  const goal = project.goal?.trim();
  const longGoal = !!goal && (goal.length > 360 || goal.split("\n").length > 7);
  const firstGoalLine = longGoal ? goal.split(/\r?\n/).find(line => /^\s*[^#\s]/.test(line))?.trim() : undefined;
  const goalPreview = firstGoalLine && firstGoalLine.length > 190 ? firstGoalLine.slice(0, 190) + "…" : firstGoalLine;
  const stateLabel = (task: ProjectTaskDetail) =>
    t(deliveryTaskStatusKey(task, drafts), { defaultValue: task.status });
  const revisionLabel = (taskId: string) => {
    const versions = drafts?.filter((row) => row.task_id === taskId && row.revision_number > 0) || [];
    const draft = versions[versions.length - 1];
    return draft ? t(...ownerDeliveryVersion(draft)) : "";
  };
  const memberStatus = (status: string) =>
    t(
      status === "paused"
        ? "projects.statePaused"
        : status === "ended" || status === "archived"
          ? "projects.statusEnded"
          : status === "queued"
            ? "projects.statusQueued"
            : "projects.statusActive",
    );
  const tasks = (
    <section className="project-task-list" aria-label={t("subpages.projectTasks")}>
      {(panel && section === "overview" ? project.tasks.slice(0, 3) : project.tasks).map((task) => {
        const status = taskStateOf(data, task);
        return (
          <button key={task.id} className="project-task-entry" onClick={() => onTask(task.id)}>
            <span>
              <strong>{task.title}</strong>
              <small>
                {[
                  revisionLabel(task.id),
                  data.members.find((member) => member.id === task.assignee)?.name ||
                    t("projectDetail.unassigned"),
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </small>
              {status.waitingOn && (
                <small>{t("employeeView.waitingOn", { task: status.waitingOn.title })}</small>
              )}
              {task.handoff && (
                <small data-testid={`handoff-line-${task.id}`}>
                  {t("projectDetail.handoffLine", {
                    from:
                      data.members.find((member) => member.id === task.handoff?.from)?.name ||
                      task.handoff.from,
                    to:
                      data.members.find((member) => member.id === task.handoff?.to)?.name ||
                      task.handoff.to,
                  })}
                  {task.handoff.reason ? ` · ${task.handoff.reason}` : ""}
                  {task.handoff.at ? ` · ${new Date(task.handoff.at * 1000).toLocaleString()}` : ""}
                </small>
              )}
            </span>
            <span className="project-task-status">
              {stateLabel(task)}
              <Icon name="chevronRight" size={14} />
            </span>
          </button>
        );
      })}
      {!project.tasks.length && <p className="project-detail-muted">{t("projectNav.noTasks")}</p>}
    </section>
  );
  return (
    <div data-testid={`project-home-${section}`}>
      {section === "overview" && (
        <div className="project-home-sections">
          <section className="project-home-goal">
            <h2>{t("projectHome.goal")}</h2>
            {!goal ? <p className="project-detail-muted">{t("projectHome.noGoal")}</p> : !panel ? (
              <p className="project-long-text">{goal}</p>
            ) : longGoal ? <>
              {goalPreview && <div className="project-goal-preview"><Markdown text={goalPreview} formattingOnly /></div>}
              <details className="project-goal-full">
                <summary><Icon name="chevronRight" size={14}/>{t("projectHome.fullGoal")}</summary>
                <Markdown text={goal} formattingOnly />
              </details>
            </> : <Markdown text={goal} formattingOnly />}
          </section>
          {!panel && <section>
            <h2>{t("projectHome.execution")}</h2>
            <p>{t(projectHomeStateKey(data))}</p>
            <p className="project-detail-muted">
              {drafts?.length
                ? t("projectDelivery.summary", { reported: data.tasks.reported || 0, pending })
                : t("projectDetail.summary", {
                    total: project.tasks.length,
                    accepted: data.tasks.accepted || 0,
                    reported: data.tasks.reported || 0,
                  })}
            </p>
          </section>}
          {!panel && <ProjectOwnerDeliveries
            data={data}
            rows={overviewDrafts}
            deliverableStacks={deliverableStacks}
            onTask={onTask}
            onArtifact={onArtifact}
            onDraft={onDraft}
            onReview={onReview}
            onDecision={onDecision}
            onDeliverableDecision={onDeliverableDecision}
            home
            readOnly={readOnly}
            loading={busy}
          />}
          {!!otherNeeds.length && (
            <section>
              <h2>{t("projectHome.decisions")}</h2>
              <ul className="project-home-needs">
                {otherNeeds.map((item) => (
                  <li key={`${item.kind}:${item.id}`}>
                    {item.text}
                    {project.tasks.some((task) => task.id === item.id) && (
                      <button className="project-text-action" onClick={() => onTask(item.id)}>
                        {t("employeeView.viewRecord")}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}
          <section>
            <div className="project-section-heading">
              <h2>{t("projectHome.plan")}</h2>
              {onNavigate && project.tasks.length > 0 && <button type="button" className="project-inline-action" onClick={() => onNavigate("plan")}>
                {t("projectHome.viewPlan")}<Icon name="chevronRight" size={14}/>
              </button>}
            </div>
            {panel && project.tasks.length > 0 && <dl className="project-progress-facts">
              <div><dt>{t("projectHome.tasksTotal")}</dt><dd>{project.tasks.length}</dd></div>
              <div><dt>{t("projectNav.running")}</dt><dd>{data.tasks.running || 0}</dd></div>
              <div><dt>{t("projectNav.accepted")}</dt><dd>{data.tasks.accepted || 0}</dd></div>
            </dl>}
            {tasks}
          </section>
        </div>
      )}
      {section === "plan" && tasks}
      {section === "team" && (
        <section aria-label={t("projectHome.team")}>
          {[...data.members, ...(data.archived_members || [])].map((member) => (
            <div className="project-home-member" key={member.id}>
              <button
                className="project-member-main"
                disabled={readOnly || !onMember}
                onClick={() => {
                  if (!readOnly) onMember?.(member.id);
                }}
              >
                <strong>{member.name}</strong>
                {member.role_title && <small>{member.role_title}</small>}
                {member.domain && <small>{member.domain}</small>}
              </button>
              <span className="project-detail-muted">{memberStatus(member.status)}</span>
              {!!project.tasks.filter((task) => task.assignee === member.id).length && (
                <ul>
                  {project.tasks
                    .filter((task) => task.assignee === member.id)
                    .map((task) => (
                      <li key={task.id}>
                        <button className="project-text-action" onClick={() => onTask(task.id)}>
                          {task.title}
                          {revisionLabel(task.id) && ` · ${revisionLabel(task.id)}`}
                        </button>{" "}
                        · {stateLabel(task)}
                      </li>
                    ))}
                </ul>
              )}
            </div>
          ))}
          {!data.members.length && !data.archived_members?.length && (
            <p>{t("projects.noMembers")}</p>
          )}
        </section>
      )}
      {section === "artifacts" && (
        <section className="project-home-artifacts" aria-label={t("projectHome.artifacts")}>
          {!panel && <p className="project-detail-muted">{t("projectHome.artifactScope")}</p>}
          {showDrafts && (
            <ProjectOwnerDeliveries
              data={data}
              rows={drafts || []}
              deliverableStacks={deliverableStacks}
              onTask={onTask}
              onArtifact={onArtifact}
              onDraft={onDraft}
              onReview={onReview}
              onDecision={onDecision}
              onDeliverableDecision={onDeliverableDecision}
              readOnly={readOnly}
              loading={busy}
              panel={panel}
            />
          )}
          {registeredFiles.length > 0 && <div className="project-registered-files">
            {panel && <h2>{t("projectDetail.files")}</h2>}
            {registeredFiles.map(({ record, artifact }) => {
              const draft = drafts?.find(row => row.artifact_id === record.id);
              const kind = t(artifact.report ? "rail.executionReport" : "rail.registeredFile");
              const source = panel ? artifact.provenance || (artifact.report ? artifact.name : "")
                : [kind, artifact.provenance].filter(Boolean).join(" · ");
              let detail = panel ? "" : t("projectHome.recordIdentity", { id: record.id });
              if (!artifact.sourceSessionId) detail = t("projectDetail.sourceUnavailable");
              else if (draft) detail = `${t(...ownerDeliveryVersion(draft))} · ${t(`projectDelivery.status.${draft.status}`)}`;
              return (
                <button type="button" className="project-delivery" key={record.id} title={record.path}
                  disabled={!artifact.sourceSessionId} onClick={() => onArtifact(record)}>
                  <Icon name="file" size={18} />
                  <span>
                    <strong>{panel && artifact.report ? kind : artifact.name}</strong>
                    {source && <small>{source}</small>}
                    {detail && <small>{detail}</small>}
                  </span>
                  <Icon name="chevronRight" size={14} />
                </button>
              );
            })}
          </div>}
          {!registeredFiles.length && !showDrafts && <p className="project-detail-muted">{t("projectDetail.noFiles")}</p>}
          {panel && (registeredFiles.length > 0 || showDrafts) && <details className="project-artifact-scope">
            <summary><Icon name="chevronRight" size={14}/>{t("projectHome.artifactScopeLabel")}</summary>
            <p>{t("projectHome.artifactScope")}</p>
          </details>}
        </section>
      )}
      {section === "settings" && (
        <div className="project-home-sections">
          <dl className="project-home-settings">
            <dt>{t("projectHome.lifecycle")}</dt>
            <dd>
              {t(
                lifecycle === "paused"
                  ? "projects.statePaused"
                  : lifecycle === "archived"
                    ? "projects.archivedTag"
                    : "projectHome.active",
              )}
            </dd>
            <dt>{t("projectHome.workspace")}</dt>
            <dd>{project.workspace || t("projectHome.noWorkspace")}</dd>
          </dl>
          {!readOnly && !data.assistant_managed && lifecycle !== "archived" && (
            <button className="project-text-action" disabled={busy} onClick={onTogglePause}>
              {t(lifecycle === "paused" ? "projectHome.resume" : "projectHome.pause")}
            </button>
          )}
          {data.assistant_managed && (
            <>
              <p className="project-detail-muted">{t("projectHome.managed")}</p>
              {/* 930 第 05 线：连续作业授权在工作现场给出 ⇒ 它的状态与撤回也在这里可发现，不再只挂在助手设置里。 */}
              {!readOnly && <ProjectAuthorityControl projectId={project.id} managed />}
            </>
          )}
          {!readOnly && !data.assistant_managed && (
            <ProjectBoundedWorkControl projectId={project.id} />
          )}
          <ProjectContractSection
            key={project.id}
            project={project}
            members={data.members}
            busy={busy}
            editable={!readOnly && data.assistant_managed === false && lifecycle === "active"}
          />
        </div>
      )}
    </div>
  );
}
