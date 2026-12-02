import {useEffect,useState} from "react";
import {useTranslation} from "react-i18next";
import {getSessionMessages,getInbox,INBOX_CHANGED,PROJECTS_CHANGED} from "../api";
import {itemsFromMessages} from "../itemsFromMessages";
import {AssistantActivity,assistantActivity,type AssistantPending} from "./AssistantActivity";
import {ArtifactOpenContext} from "./Markdown";
import {Transcript} from "./Transcript";
import type {Item} from "../types";

/** Visible running attempt only. HTTP is an observation; it never becomes the send socket. */
export function EmployeeTaskActivity({sessionId,onOpenRecord}:{sessionId:string;onOpenRecord:()=>void}){
  const {t}=useTranslation();
  const [snapshot,setSnapshot]=useState<{sid:string;items:Item[];pending:AssistantPending}|null>(null);
  const [failed,setFailed]=useState(false);
  useEffect(()=>{
    let live=true,busy=false;let timer:ReturnType<typeof setTimeout>|undefined;
    setSnapshot(null);setFailed(false);
    const read=async()=>{
      if(!live||busy||document.visibilityState==="hidden")return;
      busy=true;clearTimeout(timer);
      try{
        const [messages,inbox]=await Promise.all([getSessionMessages(sessionId),getInbox(sessionId,"pending")]);
        if(!live)return;
        const request=inbox.find(item=>item.session_id===sessionId&&item.state==="pending"&&item.kind!=="notification");
        const pending:AssistantPending=request?.kind==="question"?"question":request?.kind==="plan"?"planreq":request?.kind==="directory"?"dirreq":request?.kind==="approval"?"approval":undefined;
        setSnapshot({sid:sessionId,items:itemsFromMessages(messages,{}),pending});setFailed(false);
      }catch{if(live)setFailed(true);}
      finally{busy=false;if(live)timer=setTimeout(()=>void read(),4000);}
    };
    const refresh=()=>{void read();};void read();
    window.addEventListener(PROJECTS_CHANGED,refresh);window.addEventListener(INBOX_CHANGED,refresh);document.addEventListener("visibilitychange",refresh);
    return()=>{live=false;clearTimeout(timer);window.removeEventListener(PROJECTS_CHANGED,refresh);window.removeEventListener(INBOX_CHANGED,refresh);document.removeEventListener("visibilitychange",refresh);};
  },[sessionId]);
  const current=snapshot?.sid===sessionId?snapshot:null;
  const activity=assistantActivity(current?.items||[]);
  const hasActivity=!!(activity.current||activity.recent||activity.narration||current?.pending);
  return <div data-testid="employee-task-activity" data-session-id={sessionId}>
    {failed&&<p role="status" className="text-caption text-muted">{t(current?"employeeView.activityStale":"employeeView.activityUnavailable")}</p>}
    {hasActivity&&<AssistantActivity items={current!.items} todo={[]} running pending={current!.pending} compacting={false} streaming={false} subagents={0} onRespond={onOpenRecord}/>}
    {!!current?.items.length&&<details className="employee-work-record-details"><summary>{t("employeeView.activityExpand")}</summary>
      <ArtifactOpenContext.Provider value={()=>onOpenRecord()}><Transcript items={current.items} sessionId={sessionId} onApprove={()=>{}}/></ArtifactOpenContext.Provider>
    </details>}
  </div>;
}
