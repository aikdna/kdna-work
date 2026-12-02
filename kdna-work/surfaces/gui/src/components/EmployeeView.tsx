import {useCallback,useEffect,useRef,useState,type ReactNode} from "react";
import {useTranslation} from "react-i18next";
import {memberOf,memberWorkOf,taskStateOf,isCurrentRunningWorkRecord,canRespondToWorkRecord,type ProjectDetailLike,type RecordTarget} from "../projectBoard";
import {ProjectWorkRecord} from "./ProjectWorkRecord";

export type RecordSelection=RecordTarget&{key:number};
export type EmployeeRecordReading={expanded:boolean;visited:boolean};
type Props={
  detail?:ProjectDetailLike|null;memberId:string;children?:ReactNode;hasConversation?:boolean;showHeader?:boolean;
  onRenameHint?:()=>void;onStartWork?:()=>void;onSaySomething?:()=>void;startError?:string;
  recordSelection?:RecordSelection;recordReadings?:Map<string,EmployeeRecordReading>;
  responseTarget?:HTMLElement|null;
  onRecordPositioned?:(selection:RecordSelection)=>void;onRecordLoading?:(target:RecordTarget)=>()=>void;onOpenArtifact?:(target:RecordTarget,path:string)=>void;
  visible?:boolean;readOnly?:boolean;onOpenInbox?:()=>void;
};

/** One central employee stream: sustained conversation plus source-labelled task executions. */
export function EmployeeView(props:Props){
  const localReadings=useRef(new Map<string,EmployeeRecordReading>());
  return <EmployeeStream key={`${props.detail?.project?.id||""}:${props.memberId}`} {...props} recordReadings={props.recordReadings??localReadings.current}/>;
}

function EmployeeStream({detail,memberId,children,showHeader=true,recordSelection,recordReadings,responseTarget,onRecordPositioned,onRecordLoading,onOpenArtifact,visible=true,readOnly=false,onOpenInbox}:Props){
  const {t}=useTranslation();
  const member=memberOf(detail??undefined,memberId);
  if(!member)return <div role="status" className="employee-stream-status" data-testid="employee-member-unavailable">{t(detail?.members?.length?"employeeView.memberUnavailable":"projects.noMembers")}</div>;
  const work=memberWorkOf(detail??undefined,memberId);
  const active=work.filter(row=>row.currentAssignment).map(row=>taskStateOf(detail??undefined,row.task));
  // Assignments without a verified attempt belong in EmployeePanel, not in the
  // conversation. Keep this person's original records even after task handoff.
  const recordedWork=work.filter(row=>row.records.length>0);
  const records=recordedWork.flatMap(row=>row.records);
  const hasLive=records.some(record=>isCurrentRunningWorkRecord(detail??undefined,record.target));
  const defaultRecord=!hasLive?records[records.length-1]?.target.sessionId:undefined;
  return <div hidden={!visible} data-activity={active.some(state=>state.waitingOn)?"waiting":active.find(state=>state.status==="running")?.status||active[0]?.status||"idle"} className="flex-1 min-w-0 flex flex-col" data-testid="employee-surface" data-member-id={memberId}>
    {showHeader&&<h1 className="text-title font-semibold break-words">{member.name||t("employeeView.unnamed")}</h1>}
    {!!recordedWork.length&&<section className="employee-work-records" aria-label={t("employeeView.workRecords")}>
      <h2 className="text-caption text-muted">{t("employeeView.workRecords")}</h2>
      {recordedWork.map(({task,records})=>{
        return <section key={task.id} className="min-w-0" aria-label={task.title}>
          <div className="employee-work-record-row"><div className="min-w-0 flex-1">
            <h3 className="block text-body font-medium break-words">{task.title}</h3>
          </div></div>
          {records.map(record=>{
            const live=isCurrentRunningWorkRecord(detail??undefined,record.target);
            let reading=recordReadings!.get(record.target.sessionId);
            if(!reading){
              const expanded=live||record.target.sessionId===defaultRecord;
              reading={expanded,visited:expanded};recordReadings!.set(record.target.sessionId,reading);
            }
            return <EmployeeRecord key={record.target.sessionId} target={record.target} taskTitle={task.title} attempt={record.attempt} status={record.run.status}
              reading={reading} selection={recordSelection} onPositioned={onRecordPositioned} onLoading={onRecordLoading}
              responseTarget={responseTarget}
              visible={visible} live={live} readOnly={readOnly||!canRespondToWorkRecord(detail??undefined,record.target)}
              onOpenArtifact={onOpenArtifact} onOpenInbox={onOpenInbox}/>;
          })}
        </section>;
      })}
    </section>}
    <div className="employee-work-log min-w-0 py-t5">{children}</div>
  </div>;
}

function EmployeeRecord({target,taskTitle,attempt,status,reading,selection,responseTarget,onPositioned,onLoading,visible,live,readOnly,onOpenArtifact,onOpenInbox}:{
  target:RecordTarget;taskTitle:string;attempt:number;status?:string;reading:EmployeeRecordReading;selection?:RecordSelection;responseTarget?:HTMLElement|null;onPositioned?:Props["onRecordPositioned"];onLoading?:Props["onRecordLoading"];
  visible:boolean;live:boolean;readOnly:boolean;onOpenArtifact?:Props["onOpenArtifact"];onOpenInbox?:()=>void;
}){
  const {t}=useTranslation();
  const [expanded,setExpanded]=useState(reading.expanded),[visited,setVisited]=useState(reading.visited);
  const section=useRef<HTMLDetailsElement>(null),summary=useRef<HTMLElement>(null);
  const consumedSelection=useRef<number>();
  const beginRead=useCallback(()=>onLoading?.(target)??(()=>{}),[onLoading,target.projectId,target.memberId,target.taskId,target.sessionId]);
  const selected=selection?.projectId===target.projectId&&selection.memberId===target.memberId&&selection.taskId===target.taskId&&selection.sessionId===target.sessionId;
  useEffect(()=>{
    if(!selected||!visible||selection?.key===consumedSelection.current)return;
    consumedSelection.current=selection?.key;
    reading.expanded=true;reading.visited=true;setExpanded(true);setVisited(true);
    summary.current?.focus({preventScroll:true});section.current?.scrollIntoView?.({block:"nearest"});
    onPositioned?.(selection!);
  },[selected,selection?.key,visible,reading,onPositioned]);
  return <details ref={section} open={expanded} className="employee-work-record-details" data-session-id={target.sessionId}
    onToggle={event=>{const open=event.currentTarget.open;reading.expanded=open;setExpanded(open);if(open){reading.visited=true;setVisited(true);}}}>
    <summary ref={summary} data-testid={`employee-work-record-${target.taskId}`}>
      {t("employeeView.viewRecord")} · {t("projectDetail.attempt",{count:attempt})}{status&&<> · {t(`projectNav.${status}`,{defaultValue:status})}</>}
    </summary>
    {(visited||live)&&<ProjectWorkRecord onInitialRead={onLoading?beginRead:undefined} sessionId={target.sessionId} showBack={false} live={live} visible={visible&&(expanded||live)} contentVisible={expanded}
      responseTarget={responseTarget} responseSource={`${taskTitle} · ${t("projectDetail.attempt",{count:attempt})}`}
      readOnly={readOnly} onOpenInbox={onOpenInbox} onOpenArtifact={path=>onOpenArtifact?.(target,path)}/>}
  </details>;
}
