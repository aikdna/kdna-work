import {Fragment,useCallback,useEffect,useRef,useState} from "react";
import {useTranslation} from "react-i18next";
import {continueProject,getAssistantProjectUpdates,INBOX_CHANGED,PROJECTS_CHANGED,type AssistantProjectUpdate} from "../api";
import {Icon} from "./Icon";

export function AssistantProjectUpdates({connected,onOpen}:{connected:boolean;onOpen:(projectId:string,taskId:string)=>void}) {
  const {t}=useTranslation();
  const [rows,setRows]=useState<AssistantProjectUpdate[]>([]),[failed,setFailed]=useState(false),[expanded,setExpanded]=useState(false);
  const [resuming,setResuming]=useState<string|null>(null),[resumeError,setResumeError]=useState<{project_id:string;text:string}|null>(null);
  const generation=useRef(0),alive=useRef(true);
  const refresh=useCallback(async()=>{
    const ticket=++generation.current;
    try{const result=await getAssistantProjectUpdates();if(alive.current&&ticket===generation.current){setRows(result);setFailed(false);}}
    catch{if(alive.current&&ticket===generation.current)setFailed(true);}
  },[]);
  // WF-30: the row carries the real reason a run stopped and the one action that continues the
  // project. This strip is where the person reads that the project stopped, so the reason and the
  // action belong here rather than only in prose inside `summary` (or only on the inbox notice).
  const resume=useCallback(async(row:AssistantProjectUpdate)=>{
    setResuming(row.project_id);setResumeError(null);
    const result=await continueProject(row.project_id,row.task_id||undefined);
    if(!alive.current)return;
    setResuming(null);
    if(!result.ok)setResumeError({project_id:row.project_id,text:result.error||t("assistantDesk.projectResumeFailed",{reason:""})});
    else void refresh();
  },[refresh,t]);
  useEffect(()=>{
    alive.current=true;
    const update=()=>{if(connected)void refresh();};update();
    window.addEventListener(PROJECTS_CHANGED,update);window.addEventListener(INBOX_CHANGED,update);
    return()=>{alive.current=false;generation.current++;window.removeEventListener(PROJECTS_CHANGED,update);window.removeEventListener(INBOX_CHANGED,update);};
  },[connected,refresh]);
  if(!failed&&!rows.length)return null;
  return <section className="assistant-project-updates" aria-label={t("assistantDesk.projectUpdates")} data-testid="assistant-project-updates">
    <div className="assistant-activity-label">{t("assistantDesk.projectUpdates")}</div>
    {failed&&<div role="alert" className="assistant-notice">{t("assistantDesk.projectUpdatesFailed")} <button className="assistant-text-button" onClick={()=>void refresh()}>{t("common.retry")}</button></div>}
    {(expanded?rows:rows.slice(0,3)).map(row=><Fragment key={row.project_id}>
      <button className="assistant-project-update" data-project-id={row.project_id} onClick={()=>onOpen(row.project_id,row.task_id)}>
        <span className="assistant-project-update-title"><strong>{row.title}</strong><Icon name="chevronRight" size={15}/></span>
        <span className="assistant-project-update-state">{!connected||failed?t("assistantDesk.projectStateStale"):row.waiting_for.length?t("assistantDesk.waitingForYou"):t(`assistantDesk.projectState_${row.state}`)} · {t(`assistantDesk.projectPhase_${row.phase}`)}</span>
        {row.summary&&<span className="assistant-project-update-summary">{row.summary}</span>}
        {(row.review_status||row.owner_decision)&&<span className="assistant-project-update-state">{[
          row.review_status ? t(`assistantDesk.projectReview_${row.review_status}`) : "",
          t(row.owner_decision?.status === "accepted" ? "projectDelivery.status.accepted"
            : row.owner_decision?.status === "returned" ? "projectDelivery.status.returned"
            : row.owner_decision?.status === "partial" ? "projectDelivery.status.pending"
            : "assistantDesk.projectAwaitingAcceptance"),
        ].filter(Boolean).join(" · ")}</span>}
      </button>
      {row.failed_reason?<div className="assistant-project-failure" data-testid="project-failure-reason">
        <span className="assistant-project-failure-reason">{t("assistantDesk.projectFailure",{reason:row.failed_reason})}</span>
        {row.next_action?.action==="continue_project"&&<button className="assistant-text-button" data-testid="project-continue"
          disabled={resuming===row.project_id} onClick={()=>void resume(row)}>{t("assistantDesk.continueProject")}</button>}
        {resumeError?.project_id===row.project_id&&<p role="status" className="assistant-notice">{resumeError.text}</p>}
      </div>:null}
    </Fragment>)}
    {rows.length>3&&<button className="assistant-text-button" aria-expanded={expanded} onClick={()=>setExpanded(value=>!value)}>{t(expanded?"approval.showLess":"assistantDesk.moreProjectUpdates")}</button>}
  </section>;
}
