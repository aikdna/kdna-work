import {useEffect,useId,useLayoutEffect,useRef,useState} from "react";
import {createPortal} from "react-dom";
import {useTranslation} from "react-i18next";
import {ASSISTANT_CONTEXT_CHANGED,WALL_CHANGED,PROJECTS_CHANGED,createProjectTaskFollowup,
  type ProjectDetail,type ProjectTaskDetail,type CreateProjectTaskFollowupRequest,type ProjectOwnerDelivery} from "../api";
import {projectFollowupFileLabel,projectFollowupMembers,projectFollowupPlannedReviews,projectFollowupSource} from "../projectFollowup";
import {usePanelDialog} from "../usePanelDialog";

type Props={data:ProjectDetail;task:ProjectTaskDetail;loading:boolean;onCreated:(task:ProjectTaskDetail)=>void;
  ownerRevision?:ProjectOwnerDelivery|null};
const plannedTaskKey=(task:ProjectTaskDetail)=>JSON.stringify([task.assignee,task.title,task.instructions,task.criteria]);
const stalePlanValue=":unavailable";

/** Queue an explicit followup or bind the source to a queued review task. */
export function ProjectTaskFollowupControl({data,task,loading,onCreated,ownerRevision}:Props){
  const {t}=useTranslation();
  const [kind,setKind]=useState<"review"|"revision">("review");
  const [confirmation,setConfirmation]=useState<string|null>(null);
  const [artifactIds,setArtifactIds]=useState<string[]>([]),[assignee,setAssignee]=useState("");
  const [plannedTarget,setPlannedTarget]=useState<{id:string;key:string}|null>(null);
  const [feedback,setFeedback]=useState(""),[supplemental,setSupplemental]=useState(false),[paths,setPaths]=useState("");
  const [error,setError]=useState(""),[busy,setBusy]=useState(false);
  const dialog=useRef<HTMLDivElement>(null),cancel=useRef<HTMLButtonElement>(null),id=useId();
  const alive=useRef(true),sequence=useRef(0),locked=useRef(false),draftSource=useRef<string|null>(null);
  const lastRequest=useRef<{payload:string;id:string}|null>(null);
  const handledOwnerRevision=useRef<ProjectOwnerDelivery|null>(null);
  const source=projectFollowupSource(data,task);
  const eligible=!data.assistant_managed&&data.project.status==="active"&&["reported","accepted"].includes(task.status);
  const identity=eligible?source?.identity??null:null;
  const currentIdentity=useRef(identity);currentIdentity.current=identity;
  const shown=!!confirmation&&confirmation===identity;
  const members=source?projectFollowupMembers(data,source,kind):[];
  const plans=kind==="review"?projectFollowupPlannedReviews(data,task.id,members):[];
  const selectedPlan=plans.find(({task:row})=>row.id===plannedTarget?.id&&plannedTaskKey(row)===plannedTarget.key);
  const hasPlan=kind==="review"&&!!plannedTarget;
  const stalePlan=hasPlan&&!selectedPlan;
  const destination=selectedPlan?.member.id??assignee;
  const criteria=selectedPlan?.task.criteria??task.criteria;
  const targetKey=JSON.stringify(members.map(member=>[member.id,member.resident_ref]).sort());
  const currentTarget=useRef(targetKey);currentTarget.current=targetKey;
  const observedTargets=useRef<string|null>(null);
  const close=()=>{if(!locked.current)setConfirmation(null);};
  usePanelDialog(dialog,shown,id,close);
  useLayoutEffect(()=>{if(shown)cancel.current?.focus();},[shown]);
  useLayoutEffect(()=>{
    if(confirmation&&(confirmation!==identity||observedTargets.current!==targetKey)){
      // Preserve this project's draft and refusal, but require an explicit look at the new source.
      ++sequence.current;locked.current=false;setBusy(false);setConfirmation(null);
      setError(previous=>previous||t("projectDetail.followupSourceChanged"));
    }
  },[confirmation,identity,targetKey,t]);
  useEffect(()=>{
    alive.current=true;
    const changed=()=>{++sequence.current;locked.current=false;currentIdentity.current=null;
      setBusy(false);setConfirmation(null);setFeedback("");setArtifactIds([]);setAssignee("");
      setPlannedTarget(null);
      setPaths("");setSupplemental(false);setError("");lastRequest.current=null;draftSource.current=null;};
    window.addEventListener(ASSISTANT_CONTEXT_CHANGED,changed);window.addEventListener(WALL_CHANGED,changed);
    return()=>{alive.current=false;++sequence.current;
      window.removeEventListener(ASSISTANT_CONTEXT_CHANGED,changed);window.removeEventListener(WALL_CHANGED,changed);};
  },[]);
  const open=(next:"review"|"revision",trigger?:HTMLButtonElement)=>{
    if(!identity||!source||loading||locked.current)return false;
    const targets=projectFollowupMembers(data,source,next);
    if(!targets.length)return false;
    trigger?.focus();setKind(next);
    if(draftSource.current!==identity){
      setArtifactIds([]);setPaths("");setSupplemental(false);setPlannedTarget(null);draftSource.current=identity;
    }
    setAssignee(previous=>targets.some(member=>member.id===previous)?previous:"");
    observedTargets.current=JSON.stringify(targets.map(member=>[member.id,member.resident_ref]).sort());
    setConfirmation(identity);
    return true;
  };
  useEffect(()=>{
    if(!ownerRevision||handledOwnerRevision.current===ownerRevision||loading)return;
    handledOwnerRevision.current=ownerRevision;
    const receipt=ownerRevision.decision;
    if(!source||!receipt||receipt.verdict!=="return"||ownerRevision.task_id!==task.id
        ||source.attempt!==ownerRevision.attempt||source.reportSha256!==ownerRevision.report_sha256
        ||!source.artifacts.some(row=>row.id===ownerRevision.artifact_id&&row.sha256===ownerRevision.artifact_sha256)){
      setError(t("projectDetail.followupSourceChanged"));return;
    }
    if(!open("revision")){setError(t("projectDelivery.revisionUnavailable"));return;}
    setError("");setFeedback(receipt.feedback);setArtifactIds([ownerRevision.artifact_id]);
    if(projectFollowupMembers(data,source,"revision").some(member=>member.id===ownerRevision.author_id)){
      setAssignee(ownerRevision.author_id);
    }
  });
  const extraPaths=paths.split(/\r?\n/).map(path=>path.trim()).filter(Boolean);
  const canCreate=shown&&!loading&&!busy&&!!source&&artifactIds.length>0
    &&artifactIds.every(artifact=>source.artifacts.some(row=>row.id===artifact))
    &&!stalePlan&&members.some(member=>member.id===destination)&&(kind!=="revision"||!!feedback.trim())
    &&(!supplemental||extraPaths.length>0);
  const create=async()=>{
    if(!canCreate||!source||!confirmation||confirmation!==currentIdentity.current||locked.current)return;
    const body:Omit<CreateProjectTaskFollowupRequest,"request_id">={kind,source_attempt:source.attempt,
      source_report_sha256:source.reportSha256,artifact_ids:[...artifactIds].sort(),assignee:destination,feedback,
      ...(selectedPlan?{target_plan_task_id:selectedPlan.task.id}:{}),
      ...(supplemental?{supplemental_paths:extraPaths}:{})};
    const payload=JSON.stringify([data.project.id,task.id,body]);
    try{if(lastRequest.current?.payload!==payload)lastRequest.current={payload,id:crypto.randomUUID()};}
    catch{setError(t("api.projectFollowupFailed"));return;}
    locked.current=true;setBusy(true);setError("");const seq=++sequence.current;
    const observed=confirmation,targets=targetKey;
    const current=()=>alive.current&&seq===sequence.current&&currentIdentity.current===observed&&currentTarget.current===targets;
    try{
      const result=await createProjectTaskFollowup(data.project.id,task.id,{...body,request_id:lastRequest.current!.id});
      if(!current())return;
      setConfirmation(null);setPlannedTarget(null);onCreated(result.task);
      window.dispatchEvent(new Event(PROJECTS_CHANGED));
    }catch(reason){if(current()){setError(reason instanceof Error?reason.message:String(reason));}}
    finally{if(current()){locked.current=false;setBusy(false);}}
  };
  if(data.assistant_managed||!["reported","accepted"].includes(task.status))return null;
  const reviewTargets=source?projectFollowupMembers(data,source,"review"):[];
  const revisionTargets=source?projectFollowupMembers(data,source,"revision"):[];
  return <section className="project-followup-control" aria-label={t("projectDetail.followupActions")}>
    <div className="project-authority-actions">
      <button type="button" className="project-text-action" disabled={!identity||loading||busy||!reviewTargets.length}
        onClick={event=>open("review",event.currentTarget)}>{t("projectDetail.followupReview")}</button>
      <button type="button" className="project-text-action" disabled={!identity||loading||busy||!revisionTargets.length}
        onClick={event=>open("revision",event.currentTarget)}>{t("projectDetail.followupRevision")}</button>
    </div>
    {!identity&&<p className="project-detail-muted">{t(eligible?"projectDetail.followupUnavailable":"projectDetail.followupInactive")}</p>}
    {identity&&!reviewTargets.length&&<p className="project-detail-muted">{t("projectDetail.followupNoReviewer")}</p>}
    {error&&!shown&&<p role="alert" className="project-detail-error">{error}</p>}
    {shown&&source&&createPortal(<div ref={dialog} className="promote-backdrop" role="dialog" aria-modal="true" tabIndex={-1}
      aria-labelledby={`${id}-title`} aria-describedby={`${id}-description`} data-testid="project-followup-dialog">
      <div className="promote-card project-followup-card">
        <h3 id={`${id}-title`}>{t(kind==="review"?"projectDetail.followupReview":"projectDetail.followupRevision")}</h3>
        <div className="project-followup-body">
          <p id={`${id}-description`}>{t(plans.length||hasPlan?"projectDetail.followupReviewExplanation":"projectDetail.followupExplanation")}</p>
          <p data-testid="project-followup-source">{task.title} · {source.author?.name||t("projectDetail.followupUnknownAuthor",{id:source.authorId})} · {t("projectDetail.attempt",{count:source.attemptNumber})}</p>
          <fieldset disabled={busy}><legend>{t("projectDetail.followupFiles")}</legend>
            {source.artifacts.map(artifact=>{const label=projectFollowupFileLabel(data.project.workspace,artifact);return <label className="project-followup-check" key={artifact.id}>
              <input type="checkbox" disabled={busy} checked={artifactIds.includes(artifact.id)} onChange={event=>setArtifactIds(previous=>event.target.checked?[...previous,artifact.id]:previous.filter(value=>value!==artifact.id))}/>
              <span><strong>{label.name}</strong>{label.relative&&<small>{label.relative}</small>}</span>
            </label>;})}
          </fieldset>
          {!!(plans.length||hasPlan)&&<label className="promote-row" htmlFor={`${id}-planned-target`}>
            <span>{t("projectDetail.followupPlanTarget")}</span>
            <select id={`${id}-planned-target`} name="planned_review_task" disabled={busy}
              aria-describedby={stalePlan?`${id}-planned-target-error`:undefined}
              value={stalePlan?stalePlanValue:selectedPlan?.task.id??""} onChange={event=>{
                const row=plans.find(entry=>entry.task.id===event.target.value)?.task;
                setPlannedTarget(row?{id:row.id,key:plannedTaskKey(row)}:null);
                setError("");
              }}>
              {stalePlan&&<option value={stalePlanValue} disabled>{t("projectDetail.followupPlanUnavailable")}</option>}
              <option value="">{t("projectDetail.followupNewReview")}</option>
              {plans.map(({task:row,member})=><option key={row.id} value={row.id}>{row.title} · {member.name}</option>)}
            </select>
          </label>}
          {stalePlan&&<p role="alert" id={`${id}-planned-target-error`} className="promote-error">{t("projectDetail.followupPlanChanged")}</p>}
          {!hasPlan&&<label className="promote-row"><span>{t("projectDetail.followupTo")}</span>
            <select aria-label={t("projectDetail.followupTo")} disabled={busy} value={assignee} onChange={event=>setAssignee(event.target.value)}>
              <option value="">{t("projectDetail.followupSelectMember")}</option>
              {members.map(member=><option key={member.id} value={member.id}>{member.name} · {member.role_title}</option>)}
            </select>
          </label>}
          {kind==="review"&&!stalePlan&&<div><p>{t("projectDetail.followupCriteria")}</p>
            <ul>{criteria.map((criterion,index)=><li key={index}>{criterion}</li>)}</ul>
            {!criteria.length&&<p className="promote-hint">{t("projectDetail.noCriteria")}</p>}
          </div>}
          <label className="project-followup-field"><span id={`${id}-feedback-label`}>{t(kind==="revision"?"projectDetail.followupFeedbackRequired":"projectDetail.followupFeedbackOptional")}</span>
            <textarea aria-labelledby={`${id}-feedback-label`} disabled={busy} value={feedback} onChange={event=>setFeedback(event.target.value)} rows={3}/>
          </label>
          <label className="project-followup-check"><input type="checkbox" disabled={busy} checked={supplemental} onChange={event=>setSupplemental(event.target.checked)}/>
            <span>{t("projectDetail.followupSupplemental")}</span></label>
          {supplemental&&<label className="project-followup-field"><span id={`${id}-paths-label`}>{t("projectDetail.followupPaths")}</span>
            <textarea aria-labelledby={`${id}-paths-label`} disabled={busy} rows={3} value={paths} onChange={event=>setPaths(event.target.value)} placeholder={t("projectDetail.followupPathsExample")}/>
            <small className="promote-hint">{t("projectDetail.followupPathsNote",{root:data.project.workspace})}</small>
          </label>}
          <details className="project-detail-fold" data-testid="project-followup-version"><summary>{t("projectDetail.followupVersion")}</summary>
            <p className="project-long-text">{t("projectDetail.followupReportHash")}: {source.reportSha256}</p>
            {source.artifacts.map(artifact=><div className="project-followup-version-file" key={artifact.id}>
              <strong>{projectFollowupFileLabel(data.project.workspace,artifact).name}</strong>
              {artifact.source_path&&<p>{t("projectDetail.followupOriginalPath")}: <span>{artifact.source_path}</span></p>}
              <p>{t("projectDetail.followupSnapshot")}: <span>{artifact.path}</span></p>
              <p>{t("projectDetail.followupFileHash")}: <span>{artifact.sha256}</span></p>
            </div>)}
          </details>
          {error&&<p role="alert" className="promote-error">{error}</p>}
        </div>
        <div className="promote-actions">
          <button type="button" ref={cancel} className="project-text-action" disabled={busy} onClick={close}>{t("common.cancel")}</button>
          <button type="button" className="project-text-action" disabled={!canCreate} data-testid="project-followup-confirm" onClick={()=>void create()}>
            {t(hasPlan?(busy?"projectDetail.followupBinding":"projectDetail.followupBindReview")
              :busy?"projectDetail.followupCreating":kind==="review"?"projectDetail.followupCreateReview":"projectDetail.followupCreateRevision")}</button>
        </div>
      </div>
    </div>,document.body)}
  </section>;
}
