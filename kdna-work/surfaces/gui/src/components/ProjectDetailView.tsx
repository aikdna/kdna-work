import { useEffect, useId, useLayoutEffect, useRef, useState, type MutableRefObject, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import {
  projectTaskFollowupOf,projectTaskRunWorkspace,pauseProject,resumeProject,ASSISTANT_CONTEXT_CHANGED, WALL_CHANGED, PROJECTS_CHANGED, getProjectDetail, readArtifact, runProjectTask, retryProjectTask, handoffProjectTask, ProjectTaskRunError,
  type ProjectDetail as ProjectDetailData, type ProjectTaskDetail, type ProjectArtifactRecord, type ArtifactContent,
  type PreparedProjectFeedback, type ProjectTaskRun, type ProjectOwnerDelivery, type ProjectOwnerDeliveryDecision,
} from "../api";
import { PageAction, PageActions, PageBack, PageShell, PageTitle, PageRefresh } from "./PageShell";
import { Markdown } from "./Markdown";
import { ArtifactViewer } from "./RightRail";
import { Icon } from "./Icon";
import { ProjectFeedbackPanel } from "./ProjectFeedbackPanel";
import {ProjectHomeContent,PROJECT_HOME_SECTIONS,activeProjectNeedsOf,deliveryTaskStatusKey,projectHomeStateKey,type ProjectHomeSection} from "./ProjectHomeContent";
import {ProjectOwnerDeliveries,ownerDeliveryKey,ownerDeliveryVersion} from "./ProjectOwnerDeliveries";
import {extractReviewEvidenceChips,type DeliverableStack,type ReviewEvidenceChip} from "../api/projectDeliverables";
import {projectArtifactsOf} from "../projectArtifacts";
import { recordTargetOf, type RecordTarget } from "../projectBoard";
import { usePanelDialog } from "../usePanelDialog";
import { ProjectTaskFollowupControl } from "./ProjectTaskFollowupControl";
import { ProjectTaskSupplements } from "./ProjectTaskSupplements";
import { TaskWorktreePanel } from "./TaskWorktreePanel";
import { normalizeWorktreeRecord } from "../api/projectWorktrees";
import { TaskJudgmentPicker, taskJudgmentErrorKey, type TaskJudgmentChoice } from "./TaskJudgmentPicker";
import type { TaskJudgmentReference } from "../types";
import "./ProjectDetailView.css";

export type ProjectReadingState={intent?:number;section?:ProjectHomeSection;taskId?:string;recordSession?:string;file?:{session:string;path:string;recordId?:string};scrolls?:Record<string,number>};
export type ProjectJudgmentIntent = { assignee:string; attempt:string; reference?:TaskJudgmentReference };
type Props = {selection: {id:string; taskId?:string;recordSessionId?:string;openKey?:number;title?:string;judgmentIntent?:ProjectJudgmentIntent}; onBack?:()=>void; onComposeFeedback?: (draft:PreparedProjectFeedback)=>boolean; feedbackContextKey?:string;onOpenInbox?:()=>void;
  readingState?:MutableRefObject<ProjectReadingState>;onMember?:(id:string)=>void;onTitle?:(title:string)=>void;
  onComposeArtifact?:(record:ProjectArtifactRecord,source:string,taskTitle:string)=>void;
  onOpenRecord?:(target:RecordTarget)=>void;
  onViewArtifact?:(source:string,path:string,record:ProjectArtifactRecord|undefined,taskTitle:string|undefined,protectedSource:boolean,backLabel:string)=>void;
  teamControls?:ReactNode;
  /** A historical reading entrance stays read-only even if the fresh detail is now active. */
  readOnly?:boolean;backLabel?:string;floating?:boolean;
};
type OpenFile = {session:string; path:string; content:ArtifactContent|null; protectedSession:boolean;recordId?:string};
const filename = (path:string) => path.split(/[\\/]/).pop() || path;
const REVISION_OUTPUT_REQUIRED = "delivery_revision_output_required";

function ProjectAttemptJudgment({run}: {run: ProjectTaskRun}) {
  const {t} = useTranslation();
  const judgment = run.judgment;
  if (judgment?.mode === "none" && judgment.explicit) {
    return <p data-testid="project-attempt-judgment-none">{t("tasks.detailModeNone")}</p>;
  }
  const selection = judgment?.selection;
  if (judgment?.mode !== "selected" || !selection || !Array.isArray(selection.judgment_ids) || !selection.judgment_ids.length) return null;
  const asset = judgment.asset;
  const title = asset?.asset_id === selection.asset_id && asset.version === selection.asset_version
    ? asset.title || selection.asset_id : selection.asset_id;
  const attemptReceipt = run.session_id ? judgment.attempts?.find(attempt => attempt.session_id === run.session_id)?.read?.receipt_id : undefined;
  const readReceipt = judgment.read?.receipt?.receipt_id;
  const receipt = attemptReceipt || (typeof readReceipt === "string" ? readReceipt : "");
  const evidence = [
    {key:"tasks.detailReceipt", value:receipt},
    {key:"tasks.detailContentSha", value:judgment.hashes?.content_sha256},
    {key:"tasks.detailBlockSha", value:judgment.hashes?.prepared_block_sha256},
  ].filter(row => !!row.value);
  return <div className="min-w-0 space-y-t1 [overflow-wrap:anywhere]" data-testid="project-attempt-judgment-selected">
    <p>{t("tasks.detailModeSelected")} · {title} · {selection.asset_version}</p>
    <p>{selection.judgment_ids.map(id => <code className="mr-t2" key={id}>{id}</code>)}</p>
    {evidence.length > 0 && <details>
      <summary>{t("tasks.technicalInfo")}</summary>
      <dl className="space-y-t1">
        {evidence.map(({key,value}) => <div key={key}><dt>{t(key)}</dt><dd><code>{value}</code></dd></div>)}
      </dl>
    </details>}
  </div>;
}

/** A report can open links only in its recorded, durable attempt. Never switch the main chat. */
function reportSession(task:ProjectTaskDetail,projectId:string) {
  const sid = task.report?.evidence?.session_id;
  const parts=sid?.split("#");
  return sid&&parts?.length===4&&parts[0]===projectId&&parts[2]===task.id&&task.runs?.some(run=>run.session_id===sid)?sid:undefined;
}

type ReadableReviewCheck = {criterion:string;method:"execution"|"inspection";expected:string;observed:string;evidence_ids:string[]};
const REVIEW_METHOD_KEYS = {
  execution: "projectDetail.reviewMethod_execution",
  inspection: "projectDetail.reviewMethod_inspection",
} as const satisfies Record<ReadableReviewCheck["method"], string>;
/** Present the host assessment of this exact frozen review, never parse prose into approval. */
function readableReviewOf(task:ProjectTaskDetail,projectId:string) {
  const link=projectTaskFollowupOf(task),review=task.review,session=reportSession(task,projectId);
  if(link?.kind!=="review"||!review||!session||review.accepted!==false||review.machine_verified!==false
      ||review.evidence_linked!==true
      ||review.independent!==true||!["assessment_recorded","needs_work","unverified"].includes(review.verdict||"")
      ||review.review_task_id!==task.id||review.source_task_id!==link.source_task_id
      ||review.reviewer_session!==session||review.reviewer!==session.split("#")[1]
      ||review.assignee_session!==link.source_attempt||review.source_sha256!==link.source_sha256
      ||review.source_report_sha256!==link.source_report_sha256||review.supplemental_sha256!==link.supplemental_sha256
      ||review.detail!==task.report?.detail||!Array.isArray(review.checks)||!review.checks.length
      ||!review.checks.every(value=>{
        if(!value||typeof value!=="object"||Array.isArray(value))return false;
        const row=value as Partial<ReadableReviewCheck>;
        return typeof row.criterion==="string"&&!!row.criterion.trim()&&["execution","inspection"].includes(row.method||"")
          &&typeof row.expected==="string"&&typeof row.observed==="string"&&Array.isArray(row.evidence_ids)
          &&row.evidence_ids.every(id=>typeof id==="string");
      })||!Array.isArray(review.findings)||!review.findings.every(value=>typeof value==="string"))return null;
  const correction = task.review_correction;
  if (!correction) {
    // Keep an incomplete report in its raw reading path. The correction projection
    // has already checked the stored JSON and both reports on the host.
    try {
      const raw = (review.detail || "").trim();
      const fenced = /^```(?:json)?[ \t]*\r?\n([\s\S]*?)\r?\n```$/i.exec(raw);
      const original=JSON.parse(fenced?.[1] ?? raw);
      if(!original||typeof original!=="object"||Array.isArray(original)
          ||!Array.isArray(original.checks)||!Array.isArray(original.findings))return null;
    } catch {return null;}
  }
  const chips = extractReviewEvidenceChips(review as Record<string, any>);
  const chipByRawId = new Map<string, ReviewEvidenceChip>();
  for (const chip of chips) {
    if (chip.raw_call_id) chipByRawId.set(chip.raw_call_id, chip);
    if (chip.short_id) chipByRawId.set(chip.short_id, chip);
  }
  return {checks:review.checks as ReadableReviewCheck[],findings:review.findings as string[],
    limitation:typeof review.link_reason_text==="string"?review.link_reason_text:"",correction,
    evidenceChips:chips,chipByRawId};
}

export function ProjectDetailView(props:Props) {
  return <ProjectDetail key={`${props.selection.id}:${props.selection.taskId || ""}:${props.selection.recordSessionId||""}:${props.selection.openKey||0}:${props.feedbackContextKey || ""}:${!!props.readOnly}`} {...props}/>;
}

function ProjectDetail({selection, onBack, onComposeFeedback,readingState,onMember,onTitle,onComposeArtifact,onOpenRecord,onViewArtifact,teamControls,readOnly=false,backLabel,floating=false}:Props) {
  const {t} = useTranslation();
  const [data,setData] = useState<ProjectDetailData|null>(null);
  const [error,setError] = useState("");
  const [actionError,setActionError] = useState("");
  const [revisionFromOwner,setRevisionFromOwner]=useState<ProjectOwnerDelivery|null>(null);
  const [loading,setLoading] = useState(true);
  const explicitRecord=selection.openKey!==readingState?.current.intent&&!!selection.taskId;
  const [section,setSection]=useState<ProjectHomeSection>(readingState?.current.section||"overview");
  const pageRef=useRef<HTMLDivElement>(null);
  const [taskId,setTaskId] = useState(explicitRecord?selection.taskId!:readingState?.current.taskId??selection.taskId??"");
  const [file,setFile] = useState<OpenFile|null>(()=>!explicitRecord&&readingState?.current.file?{...readingState.current.file,content:null,protectedSession:false}:null);
  const [feedback,setFeedback] = useState(false);
  const [busy,setBusy] = useState(false);
  const [judgmentConfirmation,setJudgmentConfirmation] = useState<string|null>(null);
  const [judgmentError,setJudgmentError] = useState<{key: string; code?: string}|null>(null);
  const judgmentTrigger = useRef<HTMLButtonElement>(null), judgmentPanelId = useId();
  const [retryConfirmation,setRetryConfirmation] = useState<string|null>(null);
  const retryDialog=useRef<HTMLDivElement>(null), retryDialogId=useId();
  // G5 交接（"再派单"）：入口只在服务端说 `can_handoff` 的任务上出现，且不新增任何状态语义。
  const [handoffOpen,setHandoffOpen] = useState(false);
  const [handoffTo,setHandoffTo] = useState("");
  const [handoffReason,setHandoffReason] = useState("");
  const mutation = useRef(0), locked=useRef(false);
  const request = useRef(0), fileRequest = useRef(0), alive = useRef(true);
  const historyIdentityValid=useRef(true);
  const task = data?.project.tasks.find(row => row.id === taskId);
  const ownerDeliveries=data?.owner_deliveries;
  const followup=projectTaskFollowupOf(task);
  const sourceDrafts=followup?ownerDeliveries?.filter(row=>row.task_id===followup.source_task_id
    &&row.attempt===followup.source_attempt&&row.report_sha256===followup.source_report_sha256
    &&followup.source_manifest.some(entry=>entry.artifact_id===row.artifact_id&&entry.sha256===row.artifact_sha256))||[]:[];
  const taskDrafts=ownerDeliveries?.filter(row=>row.task_id===task?.id)||[];
  const reviewedDrafts=followup?.kind==="review"?sourceDrafts:taskDrafts;
  const shownReviewIsHistorical=reviewedDrafts.length>0&&!reviewedDrafts.some(row=>row.status==="pending");
  const showCurrentFeedback=!!(followup&&!followup.target_plan_task_id&&(Object.prototype.hasOwnProperty.call(followup,"source_requirements")
    ||Object.prototype.hasOwnProperty.call(followup,"source_requirements_sha256"))&&task?.instructions?.trim());
  const readableReview=task?readableReviewOf(task,selection.id):null;
  // Confirmation belongs to the observed interrupted attempt and its assignee, not merely
  // a task title. A refreshed handoff/new attempt requires its own explicit acknowledgement.
  const lastRetryRun=task?.runs?.length ? task.runs[task.runs.length-1] : undefined;
  const revisionOutputRequired=t("projectDetail.revisionOutputRequired");
  const activeError=actionError || (task?.status==="interrupted" && lastRetryRun?.reason===REVISION_OUTPUT_REQUIRED
    ? REVISION_OUTPUT_REQUIRED : "");
  const actionErrorText=activeError===REVISION_OUTPUT_REQUIRED ? revisionOutputRequired : activeError;
  const retrySession=task?.runs?.length ? lastRetryRun?.session_id : "";
  const retryObserved=task&&typeof task.assignee==="string"&&task.assignee.trim()
    &&typeof retrySession==="string"&&(!task.runs?.length||retrySession.trim())
    ? {attemptSessionId:retrySession,assignee:task.assignee} : null;
  const judgmentMember = data?.members.find(member => member.id === task?.assignee && !member.archived);
  const judgmentIntent=selection.taskId===taskId?selection.judgmentIntent:undefined;
  const judgmentTargetMatches=!judgmentIntent||(data?.project.id===selection.id
    &&retryObserved?.assignee===judgmentIntent.assignee&&retryObserved?.attemptSessionId===judgmentIntent.attempt);
  const judgmentIdentity = !readOnly && data?.assistant_managed === false && data.project.status === "active"
    && task?.status === "queued" && task.startable !== false && retryObserved && judgmentMember && judgmentTargetMatches
    ? JSON.stringify([data.project.id,task.id,retryObserved.assignee,retryObserved.attemptSessionId]) : null;
  const currentJudgmentIdentity = useRef(judgmentIdentity); currentJudgmentIdentity.current = judgmentIdentity;
  const judgmentShown = !!judgmentIdentity && judgmentConfirmation === judgmentIdentity;
  const openedJudgmentIntent=useRef(false);
  useEffect(()=>{
    if(!judgmentIntent||!judgmentIdentity||loading||openedJudgmentIntent.current)return;
    openedJudgmentIntent.current=true;
    setJudgmentConfirmation(judgmentIdentity);
    judgmentTrigger.current?.focus({preventScroll:true});
  },[judgmentIntent,judgmentIdentity,loading]);
  useEffect(() => {
    if (judgmentConfirmation && judgmentConfirmation !== judgmentIdentity) {
      setJudgmentConfirmation(null); setJudgmentError(null);
    }
  }, [judgmentConfirmation, judgmentIdentity]);
  const retryIdentity=!readOnly&&task&&data&&retryObserved&&!data.assistant_managed&&data.project.status==="active"&&task.status==="interrupted"
    ? JSON.stringify([data.project.id,task.id,retryObserved.assignee,retryObserved.attemptSessionId]) : null;
  const currentRetryIdentity=useRef(retryIdentity);currentRetryIdentity.current=retryIdentity;
  const retryShown=!!retryConfirmation&&retryConfirmation===retryIdentity;
  usePanelDialog(retryDialog,retryShown,retryDialogId,()=>{if(!busy)setRetryConfirmation(null);});
  useLayoutEffect(()=>{
    if(retryConfirmation&&retryConfirmation!==retryIdentity){
      // A same-project CAS refusal can refresh to a different attempt/member.
      // Close the stale confirmation but keep its explanation on this page.
      // Project/account switches already clear their own action errors below.
      ++mutation.current;locked.current=false;setBusy(false);setRetryConfirmation(null);
    }
  },[retryConfirmation,retryIdentity]);
  const location=[section,taskId,"",file?.session||"",file?.path||""].join(":");
  const onTitleRef=useRef(onTitle);onTitleRef.current=onTitle;
  useEffect(()=>{if(data)onTitleRef.current?.(data.project.title);},[data?.project.title]);
  useEffect(()=>{if(readingState)readingState.current={...readingState.current,intent:selection.openKey,section,taskId,recordSession:undefined,file:file?{session:file.session,path:file.path,recordId:file.recordId}:undefined};},[readingState,section,taskId,file?.session,file?.path,file?.recordId]);
  useLayoutEffect(()=>{if(!loading){const scroll=pageRef.current?.querySelector<HTMLElement>(".page-scroll");if(scroll)scroll.scrollTop=readingState?.current.scrolls?.[location]||0;}},[location,loading,readingState]);
  const validAttempt=(sid:string,targetTaskId:string)=>{const parts=sid.split("#");return parts.length===4&&parts[0]===selection.id&&parts[2]===targetTaskId&&!!parts[1]&&!!parts[3];};

  const load = () => {
    if(readOnly&&!historyIdentityValid.current)return;
    const seq=++request.current;
    setLoading(true); setError("");
    getProjectDetail(selection.id).then(result => {
      if(readOnly&&result.project.id!==selection.id)throw new Error("project identity changed");
      if(alive.current && seq===request.current) setData(result);
    }).catch(() => {
      if(alive.current && seq===request.current) {setData(null);setError(t("projectDetail.loadFailed"));}
    }).finally(()=>{if(alive.current && seq===request.current) setLoading(false);});
  };
  useEffect(()=>{
    alive.current=true; load();
    const changed=()=>load();
    const identity=()=>{if(readOnly)historyIdentityValid.current=false;++request.current;++fileRequest.current;++mutation.current;locked.current=false;setBusy(false);setRetryConfirmation(null);setJudgmentConfirmation(null);setJudgmentError(null);setFile(null);setData(null);setFeedback(false);setActionError("");setRevisionFromOwner(null);if(!readOnly)load();};
    window.addEventListener(PROJECTS_CHANGED,changed);
    window.addEventListener(ASSISTANT_CONTEXT_CHANGED,identity);
    window.addEventListener(WALL_CHANGED,identity);
    return ()=>{alive.current=false;++request.current;++fileRequest.current;
      window.removeEventListener(PROJECTS_CHANGED,changed);window.removeEventListener(ASSISTANT_CONTEXT_CHANGED,identity);window.removeEventListener(WALL_CHANGED,identity);};
    // This component remounts for exact project/task/account selections.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[selection.id]);
  const openFile = async(session:string|undefined,path:string,recordId?:string) => {
    if(readOnly&&!historyIdentityValid.current)return;
    if(!session) {setActionError(t("projectDetail.sourceUnavailable"));return;}
    if(onViewArtifact){
      const record=data?.project.artifacts.find(row=>row.id===recordId);
      const title=data?.project.tasks.find(row=>row.id===record?.task_id)?.title;
      onViewArtifact(session,path,record,title,!!data?.assistant_managed,t(taskId?"projectDetail.backReport":"projectDetail.backProject"));
      return;
    }
    const seq=++fileRequest.current;
    const protectedSession=!!data?.assistant_managed || !!file?.protectedSession;
    setFile({session,path,recordId,content:null,protectedSession});setError("");
    try {
      const content=await readArtifact(session,path);
      if(alive.current && seq===fileRequest.current) setFile({session,path,recordId,content,protectedSession});
    } catch {
      if(alive.current && seq===fileRequest.current) setFile({session,path,recordId,protectedSession,content:{ok:false,path,kind:"",error:t("projectDetail.fileFailed")}});
    }
  };
  const closeFile=()=>{++fileRequest.current;setFile(null);};
  const back=()=>{if(file) closeFile();else if(taskId) setTaskId("");else onBack?.();};
  const openRegistered=(artifact:ProjectArtifactRecord)=>{
    const mapped=projectArtifactsOf(data||undefined)[data?.project.artifacts.findIndex(row=>row.id===artifact.id)??-1];
    void openFile(mapped?.sourceSessionId,artifact.path,artifact.id);
  };
  const openDraft=(row:ProjectOwnerDelivery)=>{
    if(!row.draft||!validAttempt(row.attempt,row.task_id))return;
    void openFile(row.attempt,row.draft.path,row.artifact_id);
  };
  const openDeliveryReview=(row:ProjectOwnerDelivery)=>{
    const session=row.review.reviewer_session;
    const run=data?.project.tasks.find(candidate=>candidate.id===row.task_id)?.runs?.find(candidate=>candidate.session_id===session);
    if(session&&validAttempt(session,row.task_id)&&run?.artifact)void openFile(session,run.artifact);
    else setActionError(t("projectDetail.sourceUnavailable"));
  };
  const restoredFile=useRef(false);
  useEffect(()=>{
    if(!data||restoredFile.current)return;restoredFile.current=true;
    if(!file)return;
    const record=data.project.artifacts.find(row=>row.id===file.recordId);
    const source=record?projectArtifactsOf(data)[data.project.artifacts.indexOf(record)]?.sourceSessionId:undefined;
    const valid=record?source===file.session&&record.path===file.path:data.project.tasks.some(task=>validAttempt(file.session,task.id)&&task.runs?.some(run=>run.session_id===file.session));
    if(valid)void openFile(file.session,file.path,file.recordId);else setFile({...file,content:{ok:false,path:file.path,kind:"",error:t("projectDetail.sourceUnavailable")}});
    // Restore identities only; bytes are reread and never cached as a second project truth.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[data]);
  const togglePause=async()=>{
    if(readOnly||!data||data.assistant_managed||data.project.status==="archived"||locked.current)return;
    locked.current=true;setBusy(true);setActionError("");const seq=++mutation.current;
    try{const result=data.project.status==="paused"?await resumeProject(data.project.id):await pauseProject(data.project.id);
      if(!result.ok)throw new Error(result.error||t("projectDetail.loadFailed"));
      window.dispatchEvent(new Event(PROJECTS_CHANGED));
    }catch(error){if(alive.current&&seq===mutation.current)setActionError(error instanceof Error?error.message:String(error));}
    finally{if(alive.current&&seq===mutation.current){locked.current=false;setBusy(false);load();}}
  };
  const runOrRetry=async(acknowledgedIdentity?:string, judgment?: TaskJudgmentChoice)=>{
    if(readOnly || !task || !data || data.assistant_managed || data.project.status!=="active" || locked.current) return;
    if(judgmentIntent&&!judgment)return;
    const retry=task.status==="interrupted";
    if(!retry && task.status!=="queued") return;
    if(judgment && (!judgmentShown || !retryObserved || loading || retry)) return;
    if(retry){
      if(!retryIdentity||!retryObserved||loading)return;
      if(!acknowledgedIdentity){setActionError("");setRetryConfirmation(retryIdentity);return;}
      if(acknowledgedIdentity!==retryIdentity)return;
    }else if(acknowledgedIdentity)return;
    locked.current=true;setBusy(true);setActionError("");setJudgmentError(null);const sequence=++mutation.current;
    const current=()=>alive.current&&sequence===mutation.current&&(!retry||currentRetryIdentity.current===acknowledgedIdentity);
    try {
      if(retry) {
        await retryProjectTask(data.project.id,task.id,true,retryObserved!);
      } else {
        const workspace = projectTaskRunWorkspace(task,data.project.workspace,data.assistant_managed);
        if(judgment && retryObserved) await runProjectTask(data.project.id,task.id,workspace,false,{
          selection:judgment, expected_assignee:retryObserved.assignee, expected_attempt:retryObserved.attemptSessionId,
        });
        else await runProjectTask(data.project.id,task.id,workspace);
      }
      if(retry&&current())setRetryConfirmation(null);
      if(judgment&&current()&&currentJudgmentIdentity.current===judgmentIdentity)setJudgmentConfirmation(null);
    }
    catch(e) {
      if(!current())return;
      const code=e instanceof ProjectTaskRunError ? e.code : undefined;
      if(code===REVISION_OUTPUT_REQUIRED){setActionError(code);return;}
      if(!judgment){setActionError(t("projectDetail.runFailed",{error:String((e as Error).message || e)}));return;}
      if(currentJudgmentIdentity.current!==judgmentIdentity)return;
      if(code==="KDNA_PROJECT_SELECTION_ASSIGNEE_CHANGED"||code==="KDNA_PROJECT_SELECTION_ATTEMPT_CHANGED"){
        setJudgmentConfirmation(null);setActionError(t("projectDetail.judgmentChanged"));return;
      }
      setJudgmentError({key:taskJudgmentErrorKey(code) ?? "projectDetail.judgmentRunFailed",code});
    }
    finally {if(current()) {locked.current=false;setBusy(false);load();}}
  };
  const status=(value:string)=>t(`projectNav.${value}`,{defaultValue:value});
  const doHandoff=async()=>{
    if(readOnly || !task || !data || locked.current) return;
    const to=handoffTo || (data.members.find(m=>!m.archived && m.id!==task.assignee)?.id || "");
    if(!to) {setActionError(t("projectDetail.handoffNoOne"));return;}
    locked.current=true;setBusy(true);setActionError("");const sequence=++mutation.current;
    try {await handoffProjectTask(data.project.id,task.id,to,handoffReason);setHandoffOpen(false);setHandoffReason("");setHandoffTo("");}
    catch(e) {if(alive.current && sequence===mutation.current) setActionError(t("projectDetail.handoffFailed",{error:String((e as Error).message || e)}));}
    finally {if(alive.current && sequence===mutation.current) {locked.current=false;setBusy(false);load();}}
  };
  const reportFiles = task ? data?.project.artifacts.filter(row=>row.task_id===task.id) || [] : [];
  const activeRecord=file?.recordId?data?.project.artifacts.find(row=>row.id===file.recordId):undefined;
  const openedDraft=ownerDeliveries?.find(row=>row.artifact_id===file?.recordId&&row.attempt===file?.session);
  const activeNeeds = data ? activeProjectNeedsOf(data) : [];
  const stateKey = data ? projectHomeStateKey(data) : "";
  const stateLabel = stateKey ? t(stateKey) : "";
  const needsYouLabel=activeNeeds.length?t("projects.needsYou",{count:activeNeeds.length}):"";
  const pendingDrafts = ownerDeliveries?.filter(row => row.status === "pending" && !row.decision).length ?? 0;
  const otherNeedsCount = activeNeeds.filter(item => item.kind !== "owner-delivery").length;
  const projectTitle = data?.project.title || selection.title;
  const home = !taskId && !file;
  const navigation = data && home && (
    <nav className="project-home-nav" aria-label={t("projectHome.title")}>
      {PROJECT_HOME_SECTIONS.map(item => <button type="button" key={item}
        aria-current={section === item ? "page" : undefined} onClick={() => setSection(item)}>
        {t(floating && (item === "plan" || item === "artifacts") ? `projectHome.panel_${item}` : `projectHome.${item}`)}
      </button>)}
    </nav>
  );
  const panelHeader = floating && home ? <div className="project-panel-header">
    {projectTitle && <h2 className="project-panel-name">{projectTitle}</h2>}
    {data && <div className="project-panel-status">
      {(!pendingDrafts || stateKey !== "projectDelivery.pendingHeading") && (
        <span className="project-state-chip" data-testid="project-state-chip">{stateLabel}</span>
      )}
      {pendingDrafts > 0 && <button type="button" className="project-panel-attention" onClick={() => setSection("artifacts")}>
        {t("projectHome.pendingDrafts", { count: pendingDrafts })}<Icon name="chevronRight" size={13}/>
      </button>}
      {otherNeedsCount > 0 && <span className="project-needs-you">{t("projects.needsYou", { count: otherNeedsCount })}</span>}
    </div>}
    {navigation}
  </div> : undefined;
  const deliverableStacks = (data as (ProjectDetailData & { deliverable_stacks?: DeliverableStack[] }) | null)?.deliverable_stacks;
  const openTask=(id:string)=>{setRevisionFromOwner(null);setTaskId(id);setActionError("");};
  const recordDecision=(projectId:string,row:ProjectOwnerDelivery,receipt:ProjectOwnerDeliveryDecision)=>{
    setData(previous=>{
      if(previous?.project.id!==projectId||!previous.owner_deliveries)return previous;
      const key=ownerDeliveryKey(row);
      return {...previous,owner_deliveries:previous.owner_deliveries.map(candidate=>ownerDeliveryKey(candidate)===key
        ? {...candidate,status:receipt.verdict==="accept"?"accepted":"returned",decision:receipt}:candidate),
        needs_you:previous.needs_you.filter(item=>item.kind!=="owner-delivery"||item.id!==row.artifact_id)};
    });
  };
  return <div className="project-home-root" ref={pageRef} data-project-id={selection.id} data-read-only={readOnly?"true":"false"} onScrollCapture={event=>{const target=event.target as HTMLElement;if(readingState&&target.classList.contains("page-scroll"))readingState.current={...readingState.current,scrolls:{...readingState.current.scrolls,[location]:target.scrollTop}};}}><PageShell testId="project-detail" className="project-home-shell" subnav={panelHeader}
    /* 标题行＝项目名 ＋ **状态 chip** ＋ `需要你 N`（**有事才出**）＋ 右端 `⋯`（定稿 §11.1 / 规格 §1.13）。
       chip 与"需要你"放在标题行的 **trail 端**（与标题同一行、但不进标题的可访问名 ⇒ 标题仍只读项目名）；
       生命周期沿用项目状态，项目的待验收数来自已登记稿件；`已归档` 复用既有
       `projects.archivedTag`，不另立同义词。⚠️ 右端 `⋯`（身份与职责只读浮层）**依赖批次 3 的右栏重排**
       （身份要从右栏移出来），本批不做 ⇒ 见回报"依赖 X"。 */
    trail={!floating && data && !file ? <span className="project-title-row">
      <span className="project-state-chip" data-testid="project-state-chip">{stateLabel}</span>
      {!!needsYouLabel && <span className="project-needs-you" data-testid="project-needs-you">{needsYouLabel}</span>}
    </span> : undefined}>
    <PageTitle>{file ? [filename(file.path),openedDraft?t(...ownerDeliveryVersion(openedDraft)):""].filter(Boolean).join(" · ")
      : floating && home ? t("projectHome.title") : projectTitle || t("projectHome.title")}</PageTitle>
    {(!home || (!floating && onBack)) && <PageBack label={home && backLabel ? backLabel : t(file && taskId ? "projectDetail.backReport" : home ? "subpages.backWork" : "projectDetail.backProject")} onClick={back} testId="project-detail-back"/>}
    <PageRefresh label={t("common.refresh")} onClick={()=>{if(file&&data&&!error) void openFile(file.session,file.path,file.recordId);else load();}} disabled={loading} testId="project-detail-refresh"/>
    {floating && onBack && <PageActions><PageAction label={backLabel || t("common.close")} onClick={onBack} data-testid="project-panel-close"><Icon name="x" size={16}/></PageAction></PageActions>}
    {!data ? <div className="project-detail-content">{error?<p role="alert" className="project-detail-error">{error}</p>:<p role="status">{t("common.loading")}</p>}</div> : file ? <div className="project-file" key={`${file.session}:${file.path}`}>
      <details className="project-detail-fold" data-testid="project-file-version">
        <summary>{t("projectDetail.followupVersion")}</summary>
        <p className="project-file-path">{file.path}</p>
        {activeRecord&&<>
          <p>{t("projectHome.recordIdentity",{id:activeRecord.id})}</p>
          {activeRecord.source_path&&<p>{t("projectDetail.followupOriginalPath")} · {activeRecord.source_path}</p>}
          <p>{t("projectDetail.followupFileHash")} · {activeRecord.sha256}</p>
        </>}
        {openedDraft?.draft&&!activeRecord&&<p>{t("projectDetail.followupFileHash")} · {openedDraft.artifact_sha256}</p>}
        <p>{file.session}</p>
      </details>
      {!readOnly&&activeRecord&&<button className="project-text-action" disabled={!onComposeArtifact} title={!onComposeArtifact?t("projectHome.modifyUnavailable"):undefined}
        onClick={()=>onComposeArtifact?.(activeRecord,file.session,data?.project.tasks.find(row=>row.id===activeRecord.task_id)?.title||activeRecord.task_id)}>{t("projectHome.modify")}</button>}
      <ArtifactViewer sessionId={file.session} artifact={{path:file.path,name:filename(file.path),kind:file.content?.kind || "",size:file.content?.size || 0,modified_at:0}}
        collectionLabel={openedDraft?.draft?t("projectDetail.retainedAttempt"):activeRecord?t(projectArtifactsOf(data||undefined)[data!.project.artifacts.indexOf(activeRecord)]?.report?"rail.executionReport":"rail.registeredFile"):undefined}
        content={file.content} onBack={closeFile} onReload={()=>openFile(file.session,file.path,file.recordId)}
        onOpenEntry={path=>void openFile(file.session,path)} protectedSession={file.protectedSession} pageOwned/>
    </div> : <div className="project-detail-content">
      {/* Narrow viewers keep navigation/title/actions in the strip; the same project facts
          remain readable in the scrolling body, without hiding another PageShell's actions. */}
      {!floating && <div className="project-status-inline" data-testid="project-status-inline">
        <span className="project-state-chip">{stateLabel}</span>
        {!!needsYouLabel&&<span className="project-needs-you">{needsYouLabel}</span>}
      </div>}
      {error && <p role="alert" className="project-detail-error">{error}</p>}
      {actionErrorText && !retryShown && <p role="alert" className="project-detail-error">{actionErrorText}</p>}
      {loading && !data && <p role="status">{t("common.loading")}</p>}
      {data && taskId && !task && <p role="status">{t("projectDetail.taskUnavailable")}</p>}
      {data && !taskId && <>
        {!floating && navigation}
        <ProjectHomeContent data={data} section={section} deliverableStacks={deliverableStacks} onTask={openTask} onMember={onMember} onArtifact={openRegistered}
          onDraft={openDraft} onReview={openDeliveryReview} onNavigate={floating ? setSection : undefined}
          onTogglePause={()=>void togglePause()} onDecision={recordDecision} busy={busy||loading} readOnly={readOnly}/>
        {section === "settings" && teamControls}
        {!readOnly && !data.assistant_managed && data.project.status!=="archived" && <button className="project-text-action" onClick={()=>setFeedback(true)}>{t("projects.feedbackOpen")}</button>}
      </>}
      {task && data && <>
        <header className="project-task-heading"><p>{t(deliveryTaskStatusKey(task,ownerDeliveries),{defaultValue:task.status})} · {data.members.find(m=>m.id===task.assignee)?.name || t("projectDetail.unassigned")}</p><h2>{task.title}</h2></header>
        <ProjectOwnerDeliveries key={`drafts:${task.id}`} data={data} rows={taskDrafts} deliverableStacks={deliverableStacks}
          onTask={openTask} onArtifact={openRegistered} onDraft={openDraft} onReview={openDeliveryReview}
          onDecision={recordDecision} readOnly={readOnly} loading={busy||loading} panel={floating}
          onRevise={data.assistant_managed?undefined:(row,trigger)=>{trigger.focus();setRevisionFromOwner({...row});}}/>
        {/* 合格线（判据）＋独立复查结论＝**屏上第一眼可见的一格数据**（Owner 定位清单第 1 条着力点：
            "唯一别家没有的字段；若在界面上是'要展开才找得到'的折叠，就等于没做"）。
            它原来是 `project-detail-fold` 里的最后一个折叠块；现在**提到动作行之前、直接可见**。
            沿用既有会话面语言（`project-report` 同形的 section＋h3＋正文），**不新增消息渲染组件**；
            文案**全部复用既有词条**（`projectDetail.review`／`noCriteria`／`noReview` 等），未新增一个字面。 */}
        <section className="project-criteria" aria-label={t("projectDetail.review")} data-testid="project-criteria">
          <h3>{t("projectDetail.review")}</h3>
          <ul>{task.criteria.map((criterion,i)=><li key={i}>{criterion}</li>)}</ul>
          {!task.criteria.length && <p>{t("projectDetail.noCriteria")}</p>}
          {task.review?.verdict ? <p data-testid="project-review-status">{task.review.reviewer_name} · {task.review.stale?t("projectDetail.staleReview"):task.review.verdict==="accept"?t("projectNav.accepted"):task.review.verdict==="reject"?t("projectNav.rejected"):["assessment_recorded","needs_work","unverified"].includes(task.review.verdict)?t(`assistantDesk.projectReview_${task.review.verdict}`):t("projectDetail.noReview")}<br/>
            {shownReviewIsHistorical&&task.review.reason&&<><span className="project-detail-muted">{t("projectDelivery.historicalReview")}</span><br/></>}
            {task.review.reason}
            {!reviewedDrafts.length&&!["accept","reject"].includes(task.review.verdict)&&!task.review.stale&&<><br/>{t("assistantDesk.projectAwaitingAcceptance")}</>}
          </p> : <p className="project-detail-muted">{t("projectDetail.noReview")}</p>}
        </section>
        {judgmentIntent&&!loading&&task.status==="queued"&&!judgmentIdentity&&<p role="alert" className="project-detail-error">{t("projectDetail.judgmentChanged")}</p>}
        {!judgmentIntent && !readOnly && !data.assistant_managed && data.project.status==="active" && ["queued","interrupted"].includes(task.status) && <button className="project-text-action" disabled={busy||(task.status==="interrupted"&&!retryIdentity)} onClick={event=>{event.currentTarget.focus({preventScroll:true});void runOrRetry();}}>{t(busy?(task.status==="interrupted"?"projects.retryingTask":"projects.runningTask"):task.status==="interrupted"?"projects.retryInterrupted":"projects.runQueued")}</button>}
        {judgmentIdentity && <button type="button" ref={judgmentTrigger} className="project-text-action" disabled={busy||loading}
          aria-expanded={judgmentShown} aria-controls={judgmentPanelId} onClick={()=>{
            setJudgmentError(null);setActionError("");setJudgmentConfirmation(judgmentShown?null:judgmentIdentity);
          }}>{t("projectDetail.judgmentOpen")}</button>}
        {judgmentShown && <section id={judgmentPanelId} className="min-w-0 space-y-t3 rounded-tok border border-line p-t3" aria-label={t("projectDetail.judgmentOpen")} data-testid="project-task-judgment-panel">
          <p className="project-detail-muted">{t("projectDetail.judgmentScope",{name:judgmentMember?.name})}</p>
          <TaskJudgmentPicker testPrefix="project-judgment" disabled={busy||loading} reference={judgmentIntent?.reference} onChange={()=>setJudgmentError(null)}>
            {choice => <>
              {judgmentError && <div className="text-caption">
                <p role="alert" className="project-detail-error">{t(judgmentError.key)}</p>
                {judgmentError.code && <details className="text-muted"><summary>{t("tasks.technicalInfo")}</summary><code className="break-all">{judgmentError.code}</code></details>}
              </div>}
              <div className="flex flex-wrap gap-t3">
                <button type="button" className="project-text-action" disabled={!choice||busy||loading}
                  onClick={()=>choice&&void runOrRetry(undefined,choice)}>{t(busy?"projects.runningTask":"projectDetail.judgmentRun")}</button>
                <button type="button" className="project-text-action" disabled={busy} onClick={()=>{
                  setJudgmentError(null);setJudgmentConfirmation(null);judgmentTrigger.current?.focus();
                }}>{t("common.cancel")}</button>
              </div>
            </>}
          </TaskJudgmentPicker>
        </section>}
        {/* G5：只在「没在跑」的任务上给转派入口（服务端 `can_handoff` 与后端 fail closed 同一条判据；
            这里再挡一次 running，避免入口出现）。 */}
        {!readOnly && !data.assistant_managed && data.project.status==="active" && task.can_handoff && task.status!=="running" && <>
          <button className="project-text-action" data-testid="handoff-open" disabled={busy} onClick={()=>setHandoffOpen(open=>!open)}>{t("projectDetail.handoffAction")}</button>
          {handoffOpen && <div className="project-handoff" data-testid="handoff-form">
            <label>{t("projectDetail.handoffTo")}
              <select aria-label={t("projectDetail.handoffTo")} value={handoffTo || (data.members.find(m=>!m.archived && m.id!==task.assignee)?.id || "")} onChange={e=>setHandoffTo(e.target.value)}>
                {data.members.filter(m=>!m.archived && m.id!==task.assignee).map(m=><option key={m.id} value={m.id}>{m.name}</option>)}
              </select>
            </label>
            <label>{t("projectDetail.handoffReason")}
              <input aria-label={t("projectDetail.handoffReason")} value={handoffReason} onChange={e=>setHandoffReason(e.target.value)} placeholder={t("projectDetail.handoffReasonPlaceholder")}/>
            </label>
            <button className="project-text-action" data-testid="handoff-confirm" disabled={busy} onClick={()=>void doHandoff()}>{t("projectDetail.handoffConfirm")}</button>
            <button className="project-text-action" onClick={()=>setHandoffOpen(false)}>{t("common.cancel")}</button>
          </div>}
        </>}
        {!readOnly&&!data.assistant_managed&&data.project.status==="active"&&<TaskWorktreePanel
          key={`wt:${data.project.id}:${task.id}`}
          projectId={data.project.id}
          taskId={task.id}
          taskTitle={task.title}
          initialWorktree={task.isolation&&typeof task.isolation==="object"?normalizeWorktreeRecord(task.isolation as Record<string,unknown>):null}
          onWorktreeChange={wt=>{
            setData(previous=>{
              if(!previous)return previous;
              return {...previous,project:{...previous.project,tasks:previous.project.tasks.map(row=>row.id===task.id
                ? {...row,isolation:wt?(wt as unknown as Record<string,unknown>):{}}:row)}};
            });
          }}
        />}
        {!readOnly&&<ProjectTaskFollowupControl key={task.id} data={data} task={task} loading={loading} ownerRevision={revisionFromOwner} onCreated={created=>{
          setData(previous=>{
            if(!previous)return previous;
            const tasks=previous.project.tasks;
            const updated=tasks.some(row=>row.id===created.id)
              ?tasks.map(row=>row.id===created.id?{...row,...created,can_edit_contract:false}:row)
              :[...tasks,created];
            return {...previous,project:{...previous.project,tasks:updated}};
          });
          openTask(created.id);setHandoffOpen(false);setRetryConfirmation(null);
        }}/>}
        {followup&&<section className="project-report" data-testid="project-followup-origin" aria-label={t("projectDetail.followupOrigin")}>
          <h3>{t("projectDetail.followupOrigin")}</h3>
          <p>{t(followup.kind==="review"?"projectDetail.followupReviewFrom":"projectDetail.followupRevisionFrom")} · {data.project.tasks.find(row=>row.id===followup.source_task_id)?.title||t("projectDetail.taskUnavailable")} · {[...data.members,...data.archived_members||[]].find(member=>member.id===followup.source_author)?.name||t("projectDetail.followupUnknownAuthor",{id:followup.source_author})}</p>
          <p className="project-detail-muted">{(()=>{const sourceTask=data.project.tasks.find(row=>row.id===followup.source_task_id);
            const index=sourceTask?.runs?.findIndex(run=>run.session_id===followup.source_attempt)??-1;
            return index>=0?t("projectDetail.attempt",{count:index+1}):t("projectDetail.followupUnknownAttempt");})()}</p>
          <button type="button" className="project-text-action" disabled={!data.project.tasks.some(row=>row.id===followup.source_task_id)}
            onClick={()=>openTask(followup.source_task_id)}>{t("projectDetail.followupOpenSource")}</button>
          {followup.source_manifest?.map(entry=>{
            // The manifest path is relative to the review's frozen input. The artifact ID points to the registered snapshot.
            const matches=data.project.artifacts.filter(row=>row.id===entry.artifact_id&&row.task_id===followup.source_task_id&&row.sha256===entry.sha256&&row.source_session_id===followup.source_attempt&&row.produced_by===followup.source_author);
            const record=matches.length===1?matches[0]:undefined;
            const sourceDraft=sourceDrafts.find(row=>row.artifact_id===entry.artifact_id);
            return <div key={entry.artifact_id||entry.path}>
              <button type="button" className="project-delivery" disabled={!record} onClick={()=>record&&openRegistered(record)}>{filename(entry.path)}</button>
              {sourceDraft&&<p className="project-detail-muted">{t(...ownerDeliveryVersion(sourceDraft))} · {t(`projectDelivery.status.${sourceDraft.status}`)}</p>}
            </div>;})}
          {!!followup.supplemental_manifest?.length&&<><p className="project-detail-muted">{t("projectDetail.followupSupplementalFiles")}</p><ul>{followup.supplemental_manifest.map(entry=><li key={entry.path}>{entry.path}</li>)}</ul></>}
          {!sourceDrafts.length&&<p className="project-review-note">{t("assistantDesk.projectAwaitingAcceptance")}</p>}
        </section>}
        {!!task.review?.review_task_id&&task.review.review_task_id!==task.id&&<button type="button" className="project-text-action" disabled={!data.project.tasks.some(row=>row.id===task.review!.review_task_id)}
          onClick={()=>openTask(task.review!.review_task_id!)}>{t("projectDetail.followupOpenReview")}</button>}
        {data.project.tasks.filter(row=>projectTaskFollowupOf(row)?.source_task_id===task.id).map(row=><button type="button" key={row.id} className="project-text-action"
          onClick={()=>openTask(row.id)}>{row.title} · {t(deliveryTaskStatusKey(row,ownerDeliveries),{defaultValue:row.status})}</button>)}
        {task.status==="reported"&&!reviewedDrafts.length&&<p className="project-review-note">{t("projectDetail.awaitingReview")}</p>}
        <section className="project-report" aria-label={t("projectDetail.report")}><h3>{t("projectDetail.report")}</h3>
          {readableReview?<div data-testid="project-review-report">
            {readableReview.correction&&<h4 className="font-medium mb-2">{t("projectDetail.reviewLinkedChecks")}</h4>}
            <p className="project-review-note">{t("projectDetail.reviewCoverage")}</p>
            {readableReview.limitation&&<p className="project-review-note">{readableReview.limitation}</p>}
            <ol className="space-y-5 list-decimal pl-5">
              {readableReview.checks.map((check,index)=><li key={index} data-testid="project-review-check">
                <h4 className="font-medium mb-2">{check.criterion}</h4>
                <dl className="project-home-settings">
                      <dt>{t("projectDetail.reviewMethod")}</dt><dd>{t(REVIEW_METHOD_KEYS[check.method])}</dd>
                  <dt>{t("projectDetail.reviewExpected")}</dt><dd className="project-long-text">{check.expected}</dd>
                  <dt>{t("projectDetail.reviewObserved")}</dt><dd className="project-long-text">{check.observed}</dd>
                  {!!check.evidence_ids.length && !!readableReview.evidenceChips.length && <>
                    <dt>{t("projectDetail.review")}</dt>
                    <dd className="project-delivery-chip-group">
                      {check.evidence_ids.map((eid, chipIdx) => {
                        const chip = readableReview.chipByRawId.get(eid);
                        return <span key={`${eid}-${chipIdx}`} className="project-delivery-evidence-chip" title={chip ? `${chip.summary_zh}${chip.sha256 ? ` · sha256:${chip.sha256.slice(0, 12)}` : ""}` : eid}>
                          {chip ? `${chip.short_id} · ${chip.target_path || chip.summary_zh}` : eid}
                        </span>;
                      })}
                    </dd>
                  </>}
                </dl>
              </li>)}
            </ol>
            {!!readableReview.correction?.pending_checks.length&&<section className="mt-5" aria-label={t("projectDetail.reviewPendingEvidence")}>
              <h4 className="font-medium mb-2">{t("projectDetail.reviewPendingEvidence")}</h4>
              <ul className="list-disc pl-5 space-y-2">{readableReview.correction.pending_checks.map((criterion,index)=><li key={index} className="project-long-text">{criterion}</li>)}</ul>
            </section>}
            {!!readableReview.correction?.withdrawn_checks.length&&<section className="mt-5" aria-label={t("projectDetail.reviewWithdrawn")}>
              <h4 className="font-medium mb-2">{t("projectDetail.reviewWithdrawn")}</h4>
              <ul className="list-disc pl-5 space-y-2">{readableReview.correction.withdrawn_checks.map(({criterion,reason})=><li key={criterion} className="project-long-text">
                <strong>{criterion}</strong><p>{reason}</p>
              </li>)}</ul>
            </section>}
            <h4 className="font-medium mt-5 mb-2">{t("projectDetail.reviewFindings")}</h4>
            {readableReview.findings.length?<ul className="list-disc pl-5 space-y-2">{readableReview.findings.map((finding,index)=><li className="project-long-text" key={index}>{finding}</li>)}</ul>:<p className="project-detail-muted">{t("projectDetail.reviewNoFindings")}</p>}
            {!reviewedDrafts.length&&<p className="project-review-note mt-4">{t("assistantDesk.projectAwaitingAcceptance")}</p>}
            {readableReview.correction&&<details className="project-detail-fold mt-4"><summary>{t("projectDetail.reviewInitial")}</summary>
              <Markdown text={readableReview.correction.initial_detail} onOpenArtifact={path=>void openFile(reportSession(task,selection.id),path)}/>
            </details>}
            <details className="project-detail-fold mt-4" data-testid="project-review-original"><summary>{t(readableReview.correction?"projectDetail.reviewCorrected":"projectDetail.reviewOriginal")}</summary>
              <Markdown text={task.report!.detail!} onOpenArtifact={path=>void openFile(reportSession(task,selection.id),path)}/>
            </details>
          </div>:task.report?.detail ? <Markdown text={task.report.detail} onOpenArtifact={path=>void openFile(reportSession(task,selection.id),path)}/> : <p className="project-detail-muted">{task.report?.summary || t("projectDetail.noReport")}</p>}
        </section>
        <section className="project-deliveries" aria-label={t("projectDetail.files")}><h3>{t("projectDetail.files")}</h3>
          <p className="project-detail-muted">{t("projectDetail.filesNote")}</p>
          {reportFiles.map(artifact=>{const mapped=projectArtifactsOf(data)[data.project.artifacts.indexOf(artifact)];return <button key={artifact.id} className="project-delivery" disabled={!mapped?.sourceSessionId} onClick={()=>openRegistered(artifact)} title={artifact.path}>
            <Icon name="file" size={18}/><span><strong>{filename(artifact.path)}</strong><small>{mapped?.sourceSessionId?mapped.provenance:t("projectDetail.sourceUnavailable")}</small></span><Icon name="chevronRight" size={14}/>
          </button>;})}
          {!reportFiles.length && <p className="project-detail-muted">{t("projectDetail.noFiles")}</p>}
        </section>
        <details className="project-detail-fold" open={showCurrentFeedback}>
          <summary>{t(showCurrentFeedback?"projectDetail.followupCurrentFeedback":"projectDetail.instructions")}</summary><p className="project-long-text">{task.instructions}</p>
        </details>
        <ProjectTaskSupplements data={data} task={task}/>
        {!!task.runs?.length && <details className="project-detail-fold"><summary>{t("projectDetail.attempts")}</summary>{task.runs.map((run,i)=><div key={run.session_id || i} className="project-attempt"><span>{t("projectDetail.attempt",{count:i+1})} · {status(run.status || "unknown")}</span>
          <ProjectAttemptJudgment run={run}/>
          {run.reason && <p>{run.reason===REVISION_OUTPUT_REQUIRED ? revisionOutputRequired : run.reason}</p>}
          {!run.reason && !!run.live_failures?.length && <ul className="project-detail-muted">{run.live_failures.map((f,i)=><li key={i} data-testid="project-live-failure">{f.label || f.name}{f.reason ? ` · ${f.reason}` : ""}</li>)}</ul>}{!readOnly && run.session_id && <button className="project-text-action" disabled={!onOpenRecord||!recordTargetOf(data,task.id,run.session_id)} onClick={()=>{const target=recordTargetOf(data,task.id,run.session_id!);if(target)onOpenRecord?.(target);}}>{t("employeeView.viewRecord")}</button>}{run.artifact && run.session_id && <button className="project-text-action" disabled={!validAttempt(run.session_id,task.id)} onClick={()=>void openFile(run.session_id,run.artifact!)} title={run.artifact}>{filename(run.artifact)} · {t("projectDetail.retainedAttempt")}</button>}</div>)}</details>}
      </>}
    </div>}
    {!readOnly && feedback && data && <ProjectFeedbackPanel project={data.project} onClose={()=>setFeedback(false)} onCompose={onComposeFeedback}/>}
  </PageShell>{retryShown&&task&&createPortal(
    <div ref={retryDialog} tabIndex={-1} className="promote-backdrop" role="alertdialog" aria-modal="true"
      aria-labelledby={`${retryDialogId}-title`} aria-describedby={`${retryDialogId}-description`} data-testid="project-retry-confirm">
      <div className="promote-card">
        <h3 id={`${retryDialogId}-title`}>{t("projects.retryInterrupted")}</h3>
        <p id={`${retryDialogId}-description`}>{t("projects.retryConfirm",{title:task.title})}</p>
        {actionErrorText&&<p role="alert" className="promote-error">{actionErrorText}</p>}
        <div className="promote-actions">
          <button type="button" className="project-text-action" disabled={busy} onClick={()=>setRetryConfirmation(null)}>{t("common.cancel")}</button>
          <button type="button" className="project-text-action" data-testid="project-retry-confirm-yes" disabled={busy||loading}
            onClick={()=>void runOrRetry(retryConfirmation!)}>{t(busy?"projects.retryingTask":"projects.retryInterrupted")}</button>
        </div>
      </div>
    </div>,document.body)}</div>;
}
