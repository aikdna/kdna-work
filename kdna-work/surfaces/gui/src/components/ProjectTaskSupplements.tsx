import {useTranslation} from "react-i18next";
import {type ProjectDetail,type ProjectTaskDetail} from "../api";
import {currentTaskSupplements,selectedSourceSupplements,type SupplementProjection} from "../projectSupplements";

type SupplementKind = "current" | "source";
const SUPPLEMENT_KEYS = {
  current: {
    title: "projectDetail.supplements_current",
    note: "projectDetail.supplementsNote_current",
    empty: "projectDetail.supplementsEmpty_current",
  },
  source: {
    title: "projectDetail.supplements_source",
    note: "projectDetail.supplementsNote_source",
    empty: "projectDetail.supplementsEmpty_source",
  },
} as const satisfies Record<SupplementKind, {title: string; note: string; empty: string}>;

/** Task associations and frozen source-version quotes remain separate from instructions/history. */
export function ProjectTaskSupplements({data,task}:{data:ProjectDetail;task:ProjectTaskDetail}) {
  const {t}=useTranslation();
  const current=currentTaskSupplements(task,data.project.id),source=selectedSourceSupplements(task,data.project.id);
  const members=[...data.members,...data.archived_members||[]];
  function section(projection:SupplementProjection,kind:SupplementKind) {
    if(projection.state==="absent")return null;
    const keys=SUPPLEMENT_KEYS[kind],title=t(keys.title);
    return <section className="project-supplements" aria-label={title} data-testid={`project-supplements-${kind}`}>
      <h3>{title}</h3>
      {projection.state==="unavailable"?<p className="project-detail-error">{t("projectDetail.supplementsUnavailable")}</p>:<>
        <p className="project-detail-muted">{t(keys.note)}</p>
        {projection.rows.length?<ol className="project-supplement-list">{projection.rows.map(row=>{
          const member=members.find(item=>item.id===row.source_member_id);
          const origin=data.project.tasks.find(item=>item.id===row.target_task_id);
          return <li key={row.id}>
            <blockquote className="project-long-text">{row.quote}</blockquote>
            <p className="project-detail-muted">{t("projectDetail.supplementFrom",{member:member?.name||t("projectDetail.supplementUnknownMember",{id:row.source_member_id}),
              task:origin?.title||row.target_task_id})}{member&&(member.archived||data.archived_members?.some(item=>item.id===member.id))?` · ${t("projectDetail.supplementArchived")}`:""}</p>
            <details className="project-detail-fold"><summary>{t("projectDetail.supplementCoordinates")}</summary>
              <dl className="project-home-settings">
                <dt>{t("projectDetail.supplementOriginalTask")}</dt><dd>{row.target_task_id}</dd>
                <dt>{t("projectDetail.supplementMember")}</dt><dd>{row.source_member_id}</dd>
                <dt>{t("projectDetail.supplementRecord")}</dt><dd>{row.source_session_id}</dd>
                <dt>{t("projectDetail.supplementTurn")}</dt><dd>{row.source_turn_id}</dd>
              </dl>
            </details>
          </li>;
        })}</ol>:<p className="project-detail-muted">{t(keys.empty)}</p>}
      </>}
    </section>;
  }
  return <>{section(current,"current")}{section(source,"source")}</>;
}
