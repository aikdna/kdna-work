import {useCallback,useEffect,useRef,useState,type ReactNode} from "react";
import {useTranslation} from "react-i18next";
import {memberOf,memberWorkOf,taskStateOf,isCurrentRunningWorkRecord,canRespondToWorkRecord,type ProjectDetailLike,type RecordTarget} from "../projectBoard";
import type {Item} from "../types";
import {ProjectEventTime,ProjectMemberMessage} from "./ProjectMemberMessage";
import {ProjectWorkRecord} from "./ProjectWorkRecord";

export type RecordSelection=RecordTarget&{key:number};
export type EmployeeRecordReading={expanded:boolean;visited:boolean};
type Props={
  detail?:ProjectDetailLike|null;memberId:string;children?:ReactNode;showHeader?:boolean;
  conversation?:{sessionId:string;items:Item[];render:(items:Item[],tail:boolean)=>ReactNode};
  recordSelection?:RecordSelection;recordReadings?:Map<string,EmployeeRecordReading>;
  responseTarget?:HTMLElement|null;
  onRecordToggle?:()=>void;
  onRecordPositioned?:(selection:RecordSelection)=>void;onRecordLoading?:(target:RecordTarget)=>()=>void;onOpenArtifact?:(target:RecordTarget,path:string)=>void;
  visible?:boolean;readOnly?:boolean;onOpenInbox?:()=>void;
  assistantName?:string;onContactAssistant?:()=>void;
  onOpenMember?:(memberId:string)=>void;
};

/** One central employee stream: sustained conversation plus source-labelled task executions. */
export function EmployeeView(props:Props){
  const localReadings=useRef(new Map<string,EmployeeRecordReading>());
  return <EmployeeStream key={`${props.detail?.project?.id||""}:${props.memberId}`} {...props} recordReadings={props.recordReadings??localReadings.current}/>;
}

function EmployeeStream({detail,memberId,children,showHeader=true,conversation,recordSelection,recordReadings,responseTarget,onRecordToggle,onRecordPositioned,onRecordLoading,onOpenArtifact,visible=true,readOnly=false,onOpenInbox,
  assistantName,onContactAssistant,onOpenMember}:Props){
  const {t}=useTranslation();
  const member=memberOf(detail??undefined,memberId);
  if(!member)return <div role="status" className="employee-stream-status" data-testid="employee-member-unavailable">{t(detail?.members?.length?"employeeView.memberUnavailable":"projects.noMembers")}</div>;
  const work=memberWorkOf(detail??undefined,memberId);
  const active=work.filter(row=>row.currentAssignment).map(row=>taskStateOf(detail??undefined,row.task));
  const messages=(detail?.project?.messages ?? []).filter(message => message.body && (message.frm===memberId || message.to===memberId));
  const events=messages.map(message=>({ time:message.at||0, order:message.seq,
    node:<ProjectMemberMessage key={message.id} detail={detail!} message={message} memberId={memberId}
      assistantName={assistantName} onOpenAssistant={onContactAssistant} onOpenMember={onOpenMember}/> }));
  for (const {task,records} of work) {
    for (const record of records) {
      if (record.target.sessionId===detail?.coordination?.attempt_id) continue;
      const {run,target}=record;
      // Assistant attempts were reserved before the lead sent the actual dispatch.
      // Place the execution below its receipt, including older runs without an explicit link.
      const dispatch=messages.find(message=>message.kind==="dispatch" && message.to===memberId && message.refs?.task_id===task.id
        && (message.refs.attempt ? message.refs.attempt===target.sessionId : !!message.refs.coordination && !!message.at
          && !!run.started_at && message.at>=run.started_at && message.at<=(run.ended_at??Infinity)));
      const time=Math.max(run.started_at||0,dispatch?.at||0);
      let reading=recordReadings!.get(target.sessionId);
      if (!reading) {
        reading={expanded:false,visited:false};
        recordReadings!.set(target.sessionId,reading);
      }
      events.push({time,order:Infinity,node:<li className="project-member-event" data-direction="work" key={target.sessionId}>
        <div className="project-event-meta"><ProjectEventTime at={time}/></div>
        <EmployeeRecord target={target} taskTitle={task.title} attempt={record.attempt} status={run.status}
          review={run.purpose==="review"} reading={reading} selection={recordSelection}
          onToggle={onRecordToggle} onPositioned={onRecordPositioned} onLoading={onRecordLoading} responseTarget={responseTarget}
          visible={visible} live={isCurrentRunningWorkRecord(detail??undefined,target)}
          readOnly={readOnly||!canRespondToWorkRecord(detail??undefined,target)} onOpenArtifact={onOpenArtifact} onOpenInbox={onOpenInbox}/>
      </li>});
    }
  }
  events.sort((a,b)=>a.time-b.time || a.order-b.order);

  // Member chat may also contain direct user turns. Keep their own rendering and
  // splice in the project events at the corresponding timestamps.
  let lastTime:number|undefined;
  const chatItems=conversation?.items??[];
  const chatTimes=chatItems.map(item=>{
    if ("ts" in item && item.ts) lastTime=Math.max(lastTime??0,item.ts);
    return lastTime??Infinity;
  });
  const rows:ReactNode[]=[];
  let cursor=0;
  for (const event of events) {
    const start=cursor;
    while (cursor<chatItems.length && chatTimes[cursor]<=event.time) cursor++;
    if (start<cursor) rows.push(<li key={`chat:${start}`}>{conversation!.render(chatItems.slice(start,cursor),cursor===chatItems.length)}</li>);
    rows.push(event.node);
  }
  if (cursor<chatItems.length) rows.push(<li key={`chat:${cursor}`}>{conversation!.render(chatItems.slice(cursor),true)}</li>);

  const coordinating=detail?.coordination?.member_id===memberId;
  const reviewing=member.role==="reviewer"||detail?.project?.assistant_review_member===memberId;
  const sourceTask=detail?.project?.tasks?.[0];
  const empty=reviewing ? (!sourceTask ? "employeeView.reviewUnassigned" : sourceTask.status==="interrupted"
    ? "employeeView.reviewSourceStopped" : sourceTask.status==="reported" ? "employeeView.reviewReady" : "employeeView.reviewWaiting")
    : "employeeView.noProjectMessages";
  const timeline=rows.length>0 ? <ol className="project-member-timeline" aria-label={t("employeeView.memberTimeline")} data-testid="project-member-timeline">{rows}</ol> : null;
  return <div hidden={!visible} data-activity={active.some(state=>state.waitingOn)?"waiting":active.find(state=>state.status==="running")?.status||active[0]?.status||"idle"} className="flex-1 min-w-0 flex flex-col" data-testid="employee-surface" data-member-id={memberId}>
    {showHeader&&<h1 className="text-title font-semibold break-words">{member.name||t("employeeView.unnamed")}</h1>}
    {conversation ? <div data-testid="employee-conversation" data-session-id={conversation.sessionId}>
      {timeline}
      {!chatItems.length&&conversation.render([],true)}
    </div> : timeline}
    {coordinating && <p className="project-member-status" role="status">{t("employeeView.coordinationPlanning")}</p>}
    {!rows.length && !coordinating && <p className="project-member-status">{t(empty)}</p>}
    {children}
  </div>;
}

function EmployeeRecord({target,taskTitle,attempt,status,review,reading,selection,responseTarget,onToggle,onPositioned,onLoading,visible,live,readOnly,onOpenArtifact,onOpenInbox}:{
  target:RecordTarget;taskTitle:string;attempt:number;status?:string;reading:EmployeeRecordReading;selection?:RecordSelection;responseTarget?:HTMLElement|null;onPositioned?:Props["onRecordPositioned"];onLoading?:Props["onRecordLoading"];
  visible:boolean;live:boolean;readOnly:boolean;review:boolean;onOpenArtifact?:Props["onOpenArtifact"];onOpenInbox?:()=>void;onToggle?:()=>void;
}){
  const {t}=useTranslation();
  const [expanded,setExpanded]=useState(reading.expanded),[visited,setVisited]=useState(reading.visited);
  const [liveAction,setLiveAction]=useState("");
  const section=useRef<HTMLDetailsElement>(null),summary=useRef<HTMLElement>(null);
  const consumedSelection=useRef<number>();
  const beginRead=useCallback(()=>onLoading?.(target)??(()=>{}),[onLoading,target.projectId,target.memberId,target.taskId,target.sessionId]);
  const selected=selection?.projectId===target.projectId&&selection.memberId===target.memberId&&selection.taskId===target.taskId&&selection.sessionId===target.sessionId;
  const attemptLabel=review?t("assistantDesk.projectPhase_review"):t("projectDetail.attempt",{count:attempt});
  useEffect(()=>{
    if(!selected||!visible||selection?.key===consumedSelection.current)return;
    consumedSelection.current=selection?.key;
    reading.expanded=true;reading.visited=true;setExpanded(true);setVisited(true);
    summary.current?.focus({preventScroll:true});section.current?.scrollIntoView?.({block:"nearest"});
    onPositioned?.(selection!);
  },[selected,selection?.key,visible,reading,onPositioned]);
  return <details ref={section} open={expanded} className="employee-work-record-details" data-session-id={target.sessionId}
    onToggle={event=>{const open=event.currentTarget.open;reading.expanded=open;setExpanded(open);if(open){reading.visited=true;setVisited(true);}}}>
    <summary ref={summary} onClick={onToggle} className="employee-work-record-summary" data-testid={`employee-work-record-${target.taskId}`}>
      <span className="employee-work-record-name">{t("employeeView.viewRecord")} · {taskTitle}</span>
      <span className="text-muted">{attemptLabel}</span>
      {status&&<span className="project-role-state" data-state={status} role="status">
        {t(`projectNav.${status}`,{defaultValue:status})}{live&&liveAction&&<> · {liveAction}</>}
      </span>}
    </summary>
    {(visited||live)&&<ProjectWorkRecord onInitialRead={onLoading?beginRead:undefined} sessionId={target.sessionId} showBack={false} live={live} visible={visible&&(expanded||live)} contentVisible={expanded}
      responseTarget={responseTarget} responseSource={`${taskTitle} · ${attemptLabel}`}
      readOnly={readOnly} onOpenInbox={onOpenInbox} onActivity={setLiveAction} onOpenArtifact={path=>onOpenArtifact?.(target,path)}/>}
  </details>;
}
