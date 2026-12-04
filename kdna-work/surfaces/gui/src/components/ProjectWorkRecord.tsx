import {useEffect,useLayoutEffect,useState,useRef} from "react";
import {createPortal} from "react-dom";
import {useTranslation} from "react-i18next";
import {getSessionMessages,getInbox,resolveInboxItem,INBOX_CHANGED,type InboxItem} from "../api";
import {itemsFromMessages} from "../itemsFromMessages";
import {revealResponseError} from "../responseDock";
import {InboxItemCard} from "./InboxItemCard";
import {Transcript} from "./Transcript";
import {assistantActivity} from "./AssistantActivity";
import {toolPresentation} from "../toolPresentation";
import {ArtifactOpenContext} from "./Markdown";
import type {Item} from "../types";

type Props={sessionId:string;onBack?:()=>void;onOpenArtifact:(path:string)=>void;readOnly?:boolean;
  onOpenInbox?:()=>void;showBack?:boolean;live?:boolean;visible?:boolean;contentVisible?:boolean;
  responseTarget?:HTMLElement|null;responseSource?:string;onInitialRead?:()=>()=>void;onActivity?:(label:string)=>void};

/** HTTP observation only. A task attempt never becomes a send/retry websocket. */
export function ProjectWorkRecord(props:Props){
  return <WorkRecord key={props.sessionId} {...props}/>;
}

function WorkRecord({sessionId,onBack,onOpenArtifact,readOnly=true,onOpenInbox,showBack=true,live=false,visible=true,contentVisible=true,responseTarget,responseSource,onInitialRead,onActivity}:Props){
  const {t}=useTranslation();
  const [pending,setPending]=useState<InboxItem[]>([]),[responseError,setResponseError]=useState("");
  const generation=useRef(0),resolving=useRef(false);
  const [items,setItems]=useState<Item[]|null>(null),[error,setError]=useState(false),[requestsError,setRequestsError]=useState(false);
  const [refresh,setRefresh]=useState(0);
  const manualRefresh=useRef(false);
  const responseErrorRef=useRef<HTMLParagraphElement>(null),requestsErrorRef=useRef<HTMLParagraphElement>(null);
  const [failure,setFailure]=useState({sequence:0,epoch:0,kind:"response" as "response"|"requests"});
  const revealedFailure=useRef(0);
  const [settledRead,setSettledRead]=useState(-1);
  const releaseInitialRead=useRef<(()=>void)|undefined>();
  useEffect(()=>{
    if(!onActivity)return;
    if(!live||!items){onActivity("");return;}
    const {current,proposed}=assistantActivity(items);
    const tool=current||proposed;
    onActivity(pending.length ? t("employeeView.workWaitingForResponse")
      : tool ? toolPresentation(tool.name,tool.args,tool.status,tool.phase).text : "");
  },[items,live,pending.length,onActivity,t]);
  useLayoutEffect(()=>{
    if(!visible||!contentVisible||items!==null||settledRead===refresh||!onInitialRead)return;
    const finish=onInitialRead();let active=true;
    const release=()=>{if(active){active=false;finish();}};releaseInitialRead.current=release;
    return()=>{if(releaseInitialRead.current===release)releaseInitialRead.current=undefined;release();};
  },[sessionId,visible,contentVisible,refresh,onInitialRead]);
  useLayoutEffect(()=>{
    // Both successful and failed initial reads release after their DOM has committed.
    if(settledRead===refresh){releaseInitialRead.current?.();releaseInitialRead.current=undefined;}
  },[settledRead,refresh]);

  useEffect(()=>{
    const epoch=++generation.current;let current=true,busy=false;
    const userRefresh=manualRefresh.current;manualRefresh.current=false;
    let timer:ReturnType<typeof setTimeout>|undefined;
    const read=async(userInitiated=false)=>{
      if(!current||!visible||busy)return;
      busy=true;clearTimeout(timer);
      const ownsRead=()=>current&&epoch===generation.current;
      const history=getSessionMessages(sessionId).then(messages=>{
        if(ownsRead()){setItems(itemsFromMessages(messages,{}));setError(false);}
      }).catch(()=>{if(ownsRead())setError(true);}).finally(()=>{if(ownsRead())setSettledRead(refresh);});
      const requests=getInbox(sessionId,"pending").then(inbox=>{
        if(!ownsRead())return;
        setPending(inbox.filter(row=>row.session_id===sessionId&&row.state==="pending"));setRequestsError(false);
      }).catch(()=>{
        if(!ownsRead())return;
        setRequestsError(true);
        if(userInitiated)setFailure(previous=>({sequence:previous.sequence+1,epoch,kind:"requests"}));
      });
      // The archived work is readable even while pending responses are still loading.
      await Promise.all([history,requests]);
      busy=false;
      if(current&&live&&visible&&!document.hidden)timer=setTimeout(changed,4000);
    };
    const changed=()=>{if(!document.hidden)void read();};
    // Opening or refreshing a record must work before the native webview reports visibility.
    // Only background updates are paused while the window is hidden.
    if(visible){void read(userRefresh);window.addEventListener(INBOX_CHANGED,changed);document.addEventListener("visibilitychange",changed);}
    return()=>{current=false;++generation.current;resolving.current=false;clearTimeout(timer);
      window.removeEventListener(INBOX_CHANGED,changed);document.removeEventListener("visibilitychange",changed);};
  },[sessionId,refresh,live,visible]);
  const resolve=async(id:string,resolution:string)=>{
    if(readOnly||!visible||resolving.current||!pending.some(row=>row.id===id&&row.session_id===sessionId))return;
    const epoch=generation.current;resolving.current=true;
    try{await resolveInboxItem(id,resolution);if(epoch===generation.current){setResponseError("");setRefresh(value=>value+1);}}
    catch(error){if(epoch===generation.current){
      setResponseError(error instanceof Error?error.message:String(error));
      setFailure(previous=>({sequence:previous.sequence+1,epoch,kind:"response"}));
    }}
    finally{if(epoch===generation.current)resolving.current=false;}
  };
  // A live attempt remains actionable when its history is folded. Employee
  // visibility still owns observation and the existing exact-session resolver.
  const dockResponses=visible&&!readOnly&&!!responseTarget;
  useLayoutEffect(()=>{
    if(revealedFailure.current===failure.sequence)return;
    // Never replay on source/visibility changes; only the accepted new failure
    // may reveal, inside this attempt's actual portal target.
    revealedFailure.current=failure.sequence;
    if(!dockResponses||failure.epoch!==generation.current)return;
    if(failure.kind==="response"&&responseError)revealResponseError(responseErrorRef.current,responseTarget);
    else if(failure.kind==="requests"&&requestsError&&!responseError)revealResponseError(requestsErrorRef.current,responseTarget);
  },[failure,dockResponses,responseTarget,responseError,requestsError]);
  const responses=(pending.length>0||responseError||requestsError)?<div className="conversation-record-response" data-testid="project-work-responses" data-session-id={sessionId}>
    {dockResponses&&responseSource&&<p className="text-caption text-muted" data-testid="project-work-response-source">{responseSource}</p>}
    {pending.map(item=><InboxItemCard readOnly={readOnly||!visible} key={item.id} item={item} onResolve={(id,resolution)=>void resolve(id,resolution)} compact/>)}
    {responseError&&<p ref={responseErrorRef} role="alert">{responseError}</p>}
    {requestsError&&<p ref={requestsErrorRef} role="alert">{t("employeeView.requestsFailed")}</p>}
  </div>:null;
  return <ArtifactOpenContext.Provider value={onOpenArtifact}>
    {dockResponses&&createPortal(responses,responseTarget!)}
    <section hidden={!visible||!contentVisible} data-testid="project-work-record" data-session-id={sessionId}>
    {(showBack||!live||error)&&<div className="project-record-tools">{showBack&&onBack&&<button className="assistant-text-button" onClick={onBack}>{t("projectDetail.backReport")}</button>}
      <button className="assistant-text-button" onClick={()=>{manualRefresh.current=true;setRefresh(value=>value+1);}}>{t("common.refresh")}</button></div>}
    {readOnly&&pending.length>0&&<p className="text-caption text-muted">{t("employeeView.recordRestricted")}{onOpenInbox&&<button className="assistant-text-button" onClick={onOpenInbox}>{t("shell.inbox")}</button>}</p>}
    {!dockResponses&&responses}
    {error&&<p role="alert">{t(items!==null?"employeeView.activityStale":"employeeView.loadFailed")}</p>}
    {items===null?(!error&&<p role="status">{t("common.loading")}</p>):items.length?
      <Transcript items={items} onApprove={()=>{}} sessionId={sessionId} projectRecord/>:<p>{t("employeeView.recordEmpty")}</p>}
  </section></ArtifactOpenContext.Provider>;
}
