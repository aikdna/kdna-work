import {useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode} from "react";
import {createPortal} from "react-dom";
import {useTranslation} from "react-i18next";
import {
  AUTOMATIONS_CHANGED,
  INBOX_CHANGED,
  WALL_CHANGED,
  deleteAssistantEntry,
  getAssistantWorkspace,
  getSuperAssistantStatus,
  saveAssistantEntry,
  type AssistantEntry,
  type AssistantEntryDraft,
  type SuperAssistantActivityItem,
  type SuperAssistantStatus,
} from "../api";
import {BrandMark} from "./BrandMark";
import {PageAction, PageActions, PageShell, PageTitle} from "./PageShell";
import {Icon} from "./Icon";
import {usePanelDialog, usePanelNarrow} from "../usePanelDialog";
import "./AssistantWorkspace.css";

type Tab = "plans" | "memories" | "responses";
type CardView = "overview" | Tab | "preferences";
const tabs:Tab[] = ["plans", "memories", "responses"];

const dateText = (value:string, language?:string) => value ? new Date(value).toLocaleString(language, {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"}) : "";
const localDate = (value:string) => {
  if (!value) return "";
  const date = new Date(value);
  return new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,16);
};

// The Super Assistant status card starts closed by default; users click the person icon to open it.
function initialPanelOpen(floating: boolean): boolean {
  return !floating;
}

function folderBasename(path?: string | null): string {
  if (!path) return "";
  const normalized = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const idx = normalized.lastIndexOf("/");
  return idx >= 0 ? normalized.slice(idx + 1) || normalized : normalized;
}

function isInternalWorkspacePath(path?: string | null): boolean {
  if (!path) return true;
  const normalized = path.replace(/\\/g, "/").replace(/\/+$/, "");
  if (/(?:^|\/)(?:conversations|super-assistant|state|scratch|tmp|temp)(?:\/|$)/i.test(normalized)) {
    return true;
  }
  const base = folderBasename(normalized);
  return /^(?:sa-)?[0-9a-f]{8}(?:-[0-9a-f]{3,12})*$/i.test(base);
}

function formatModelDisplay(label?: string): string {
  if (!label) return "";
  return label
    .replace(/\s*·\s*[^·]+$/, "")
    .replace(/^(?:ollama|anthropic|openai|google|deepseek|openrouter|groq|mistral|xai|kimi|qwen|minimax|zai|bedrock|vertex):/i, "")
    .trim();
}

function formatActivityTime(value: string | number | null | undefined, language?: string): string {
  if (value == null || value === "") return "";
  const ms = typeof value === "number" ? (value > 1e12 ? value : value * 1000) : Date.parse(value);
  if (!Number.isFinite(ms)) return "";
  return new Date(ms).toLocaleString(language, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function activityIcon(kind: string): "chat" | "clock" | "list" {
  if (kind === "automation") return "clock";
  if (kind === "plan") return "list";
  return "chat";
}

function EntryDetail({entry, kind, onBack, onSaved, onDeleted}: {
  entry?:AssistantEntry; kind:AssistantEntry["kind"]; onBack:()=>void;
  onSaved:(entry:AssistantEntry)=>void; onDeleted:(entry:AssistantEntry)=>void;
}) {
  const {t,i18n}=useTranslation();
  const [editing,setEditing]=useState(!entry);
  const [title,setTitle]=useState(entry?.title || "");
  const [content,setContent]=useState(entry?.content || "");
  const [due,setDue]=useState(localDate(entry?.due_at || ""));
  const [status,setStatus]=useState<AssistantEntry["status"]>(entry?.status || "active");
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [deleting,setDeleting]=useState(false);
  const [base,setBase]=useState(entry);
  const [latest,setLatest]=useState<AssistantEntry>();
  const live=useRef(true);
  useEffect(()=>{live.current=true;return()=>{live.current=false;};},[]);
  const save=async()=>{
    if (busy || !title.trim()) return;
    setBusy(true);setError("");
    try {
      const draft:AssistantEntryDraft={kind,title,content,due_at:due ? new Date(due).toISOString() : "",status};
      const result=await saveAssistantEntry(draft,base);
      if(live.current){onSaved(result);setEditing(false);}
    } catch(e) {if(live.current)setError(e instanceof Error && e.message === "entry_changed" ? "conflict" : "saveFailed");}
    finally{if(live.current)setBusy(false);}
  };
  const remove=async()=>{
    if(!entry || busy)return;
    setBusy(true);setError("");
    try{await deleteAssistantEntry(base || entry);if(live.current)onDeleted(entry);}
    catch(e){if(live.current)setError(e instanceof Error && e.message === "entry_changed" ? "conflict" : "deleteFailed");}
    finally{if(live.current)setBusy(false);}
  };
  const reviewLatest=async()=>{
    if(!entry || busy)return;
    setBusy(true);
    try{
      const rows=await getAssistantWorkspace();const updated=rows.find(row=>row.id===entry.id);
      if(live.current){if(updated){setBase(updated);setLatest(updated);setError("");}else setError("entryRemoved");}
    }catch{if(live.current)setError("loadFailed");}
    finally{if(live.current)setBusy(false);}
  };
  return <div className="assistant-entry-detail">
    <div className="assistant-local-toolbar">
      <button className="assistant-text-button" disabled={busy} onClick={onBack} aria-label={t(editing ? "assistantDesk.cancelEdit" : "assistantDesk.backList")}><Icon name="arrowLeft" size={15}/>{t(editing ? "common.cancel" : "assistantDesk.backList")}</button>
      {entry && !editing && <button className="assistant-text-button" onClick={()=>setEditing(true)}>{t("common.edit")}</button>}
    </div>
    {error && <p className="assistant-notice" role="alert">{t(`assistantDesk.${error}`)}</p>}
    {error === "conflict" && <button className="assistant-text-button" disabled={busy} onClick={()=>void reviewLatest()}>{t("assistantDesk.reviewLatest")}</button>}
    {latest && <div className="assistant-notice" role="status"><p>{t("assistantDesk.latestHelp")}</p><strong>{latest.title}</strong><p className="assistant-entry-content">{latest.content}</p>{latest.kind==="plan" && <p>{t(`assistantDesk.${latest.status}`)} · {dateText(latest.due_at,i18n.resolvedLanguage)}</p>}</div>}
    {editing ? <form className="assistant-entry-form" onSubmit={e=>{e.preventDefault();void save();}}>
      <label>{t("assistantDesk.title")}<input autoFocus required maxLength={120} value={title} onChange={e=>setTitle(e.target.value)} disabled={busy}/></label>
      <label>{t(kind === "memory" ? "assistantDesk.memoryContent" : "assistantDesk.planContent")}<textarea rows={6} maxLength={4000} value={content} onChange={e=>setContent(e.target.value)} disabled={busy}/></label>
      {kind === "plan" && <><label>{t("assistantDesk.when")}<input type="datetime-local" value={due} onChange={e=>setDue(e.target.value)} disabled={busy}/></label>
        <label>{t("assistantDesk.status")}<select value={status} onChange={e=>setStatus(e.target.value as AssistantEntry["status"])} disabled={busy}>{["active","completed","cancelled"].map(s=><option key={s} value={s}>{t(`assistantDesk.${s}`)}</option>)}</select></label></>}
      <div className="assistant-form-actions"><button className="btn btn-primary" disabled={busy || !title.trim()}>{t(busy ? "common.loading" : "common.save")}</button></div>
    </form> : <>
      <h2>{entry?.title}</h2>
      {kind === "plan" && <p className="assistant-entry-meta">{t(`assistantDesk.${entry?.status}`)}{entry?.due_at ? ` · ${dateText(entry.due_at,i18n.resolvedLanguage)}` : ""}</p>}
      <p className="assistant-entry-content">{entry?.content || t("assistantDesk.noDetail")}</p>
      <p className="assistant-entry-meta">{t("assistantDesk.updated")} · {new Date((entry?.updated_at || 0)*1000).toLocaleString(i18n.resolvedLanguage)}</p>
      <div className="assistant-delete-area">{deleting ? <>
        <p>{t(kind === "memory" ? "assistantDesk.deleteMemoryConfirm" : "assistantDesk.deletePlanConfirm")}</p>
        <div className="assistant-form-actions"><button className="btn" disabled={busy} onClick={()=>void remove()}>{t("common.delete")}</button><button className="assistant-text-button" disabled={busy} onClick={()=>setDeleting(false)}>{t("common.cancel")}</button></div>
      </> : <button className="assistant-text-button assistant-delete" onClick={()=>setDeleting(true)}>{t("common.delete")}</button>}</div>
    </>}
  </div>;
}

export function AssistantWorkspace({
  scope,
  assistantName,
  running = false,
  modelReady,
  model,
  models,
  modelLabels,
  modelLabel,
  onModelChange,
  workspace,
  onConfigureModel,
  responseCount = 0,
  responseState = "ready",
  responses,
  preferences,
  floating = false,
  visible = true,
  modal = false,
  phoneReturnKey = 0,
  onClosePreferences,
  onPreferencesVisibilityChange,
  panelOpen,
  onPanelOpenChange,
  railOpen = false,
  onToggleRail,
  actionsTarget,
  sessionPanel = false,
  onOpenResponses,
}: {
  scope:string;
  assistantName?:string;
  running?:boolean;
  modelReady?:boolean;
  model?:string;
  models?:string[];
  modelLabels?:Record<string, string>;
  modelLabel?:string;
  onModelChange?:(model:string)=>void;
  workspace?:string;
  onConfigureModel?:()=>void;
  responseCount?:number;
  responseState?:"loading"|"failed"|"ready";
  responses?:ReactNode;
  preferences?:ReactNode;
  floating?:boolean;
  visible?:boolean;
  modal?:boolean;
  phoneReturnKey?:number;
  onClosePreferences?:()=>void;
  onPreferencesVisibilityChange?:(visible:boolean)=>void;
  panelOpen?:boolean;
  onPanelOpenChange?:(open:boolean)=>void;
  railOpen?:boolean;
  onToggleRail?:()=>void;
  actionsTarget?:HTMLElement|null;
  sessionPanel?:boolean;
  onOpenResponses?:()=>void;
}) {
  const {t,i18n}=useTranslation();
  const [tab,setTab]=useState<Tab>("plans");
  const [view,setView]=useState<CardView>(sessionPanel ? "overview" : "plans");
  const [localOpen,setLocalOpen]=useState(()=>initialPanelOpen(floating));
  const open=panelOpen??localOpen;
  const setOpen=onPanelOpenChange??setLocalOpen;
  const [more,setMore]=useState(false);
  const panelRef=useRef<HTMLElement>(null);
  const openerRef=useRef<HTMLButtonElement|null>(null);
  const narrow=usePanelNarrow(panelRef,".main-chat",800,sessionPanel&&visible);
  const previousWidth=useRef(narrow), previousRail=useRef(railOpen);
  // Only the transition closes the overview. A later explicit click may open the
  // narrow auxiliary dialog, even while the shared browser remains open.
  const yieldingSpace=sessionPanel&&((narrow&&!previousWidth.current)||(railOpen&&!previousRail.current));
  const shown=visible&&open&&!yieldingSpace;
  const dialog=sessionPanel?narrow:modal;
  const preferencesShown=sessionPanel ? view==="preferences" : more;
  const setUserOpen=useCallback((next:boolean)=>{
    setOpen(next);
  },[setOpen]);

  useLayoutEffect(()=>{
    previousWidth.current=narrow;previousRail.current=railOpen;
    if(yieldingSpace)setOpen(false);
  },[narrow,railOpen,yieldingSpace,setOpen]);
  useEffect(()=>{onPreferencesVisibilityChange?.(shown&&preferencesShown);return()=>onPreferencesVisibilityChange?.(false);},[shown,preferencesShown,onPreferencesVisibilityChange]);
  useEffect(()=>{
    if(phoneReturnKey){
      setMore(true);
      setView("preferences");
      setOpen(true);
    }
  },[phoneReturnKey,setOpen]);

  const closePanel=useCallback(()=>{
    setUserOpen(false);onClosePreferences?.();
    // Modal restoration belongs to the shared hook. The wide aside returns only
    // to its own still-visible trigger, never to an unrelated page or hidden tab.
    const opener=openerRef.current;
    if(!dialog&&visible&&opener?.isConnected&&opener.getClientRects().length
        &&!opener.closest('[hidden], [inert], [aria-hidden="true"]'))opener.focus({preventScroll:true});
  },[dialog,visible,onClosePreferences,setUserOpen]);
  usePanelDialog(panelRef,floating&&shown&&dialog,"assistant-overview",closePanel);
  // After usePanelDialog captures the external opener, keep keyboard focus inside
  // the dialog if switching between overview and a sub-panel unmounts the clicked trigger.
  useLayoutEffect(()=>{
    if(!sessionPanel||!shown||!dialog)return;
    const panel=panelRef.current;
    if(!panel)return;
    const active=document.activeElement;
    if(!active||active===document.body||active===document.documentElement){
      const target=[...panel.querySelectorAll<HTMLElement>('button, a[href], input, textarea, select, [tabindex]')]
        .find(el=>el.tabIndex>=0&&!el.hasAttribute("disabled")&&el.getClientRects().length>0);
      (target||panel).focus({preventScroll:true});
    }
  },[sessionPanel,shown,dialog,view]);
  useEffect(()=>{
    if(!floating||!shown||dialog)return;
    const available=(element:HTMLElement)=>{
      if(!element.isConnected||!element.getClientRects().length)return false;
      for(let node:HTMLElement|null=element;node;node=node.parentElement){
        const style=getComputedStyle(node);
        if(node.hidden||node.inert||node.getAttribute("aria-hidden")==="true"||style.display==="none"||style.visibility==="hidden")return false;
      }
      return true;
    };
    // Remember a child layer before its handler can remove it. Its Escape must
    // not also close this overview, including WebKit's unfocused body events.
    let childEscape:KeyboardEvent|null=null;
    const childOpen=()=>[...document.querySelectorAll<HTMLElement>('[role="menu"], [role="listbox"], [role="dialog"], [aria-modal="true"], dialog[open], .dd-menu, [data-testid="mode-menu"], [data-testid="space-popover"], [data-testid="usage-popover"], [data-testid="skill-popup"]')].some(available);
    const rememberChild=(event:KeyboardEvent)=>{if(event.key==="Escape")childEscape=childOpen()?event:null;};
    const escape=(event:KeyboardEvent)=>{
      const panel=panelRef.current;
      if(event.key!=="Escape"||event.defaultPrevented||event.isComposing||event===childEscape||!panel||!available(panel)||childOpen())return;
      const target=event.target,conversation=panel.closest(".main-chat");
      if(target!==document&&target!==document.body&&target!==document.documentElement
          &&!(target instanceof Node&&(conversation?.contains(target)||panel.contains(target)||actionsTarget?.contains(target)||openerRef.current?.contains(target))))return;
      event.preventDefault();event.stopPropagation();closePanel();
    };
    document.addEventListener("keydown",rememberChild,true);
    document.addEventListener("keydown",escape);
    return()=>{document.removeEventListener("keydown",rememberChild,true);document.removeEventListener("keydown",escape);};
  },[floating,shown,dialog,closePanel,actionsTarget]);

  const [entries,setEntries]=useState<AssistantEntry[]>([]);
  const [loading,setLoading]=useState(true);
  const [error,setError]=useState(false);
  const [selection,setSelection]=useState<Partial<Record<Tab,AssistantEntry | "new">>>({});
  const [history,setHistory]=useState(false);
  const [status,setStatus]=useState<SuperAssistantStatus | null>(null);
  const [modelPickerOpen,setModelPickerOpen]=useState(false);
  const modelTriggerRef=useRef<HTMLButtonElement>(null);
  const generation=useRef(0);
  const statusGeneration=useRef(0);
  useEffect(()=>{if(!shown||view!=="overview"||running)setModelPickerOpen(false);},[shown,view,running]);

  const refresh=useCallback(async()=>{
    const generationAt=++generation.current;
    setLoading(true);setError(false);
    try{const result=await getAssistantWorkspace();if(generationAt===generation.current)setEntries(result);}
    catch{if(generationAt===generation.current)setError(true);}
    finally{if(generationAt===generation.current)setLoading(false);}
  },[]);

  const refreshStatus=useCallback(async()=>{
    if(!sessionPanel||typeof getSuperAssistantStatus!=="function")return;
    const gen=++statusGeneration.current;
    try{
      const data=await getSuperAssistantStatus();
      if(gen===statusGeneration.current)setStatus(data);
    }catch{
      // Graceful fallback to workspace entries + App props when unavailable.
    }
  },[sessionPanel]);

  useEffect(()=>{void refresh();return()=>{generation.current++;};},[scope,refresh]);
  useEffect(()=>{
    if(!sessionPanel||!visible)return;
    void refreshStatus();
    const onRefresh=()=>void refreshStatus();
    window.addEventListener(AUTOMATIONS_CHANGED,onRefresh);
    window.addEventListener(INBOX_CHANGED,onRefresh);
    window.addEventListener(WALL_CHANGED,onRefresh);
    return()=>{
      statusGeneration.current++;
      window.removeEventListener(AUTOMATIONS_CHANGED,onRefresh);
      window.removeEventListener(INBOX_CHANGED,onRefresh);
      window.removeEventListener(WALL_CHANGED,onRefresh);
    };
  },[sessionPanel,visible,scope,running,modelReady,workspace,refreshStatus]);

  const plans=entries.filter(e=>e.kind === "plan" && (history ? e.status !== "active" : e.status === "active")).sort((a,b)=>(a.due_at || "9999").localeCompare(b.due_at || "9999"));
  const memories=entries.filter(e=>e.kind === "memory");
  const counts={plans:entries.filter(e=>e.kind === "plan" && e.status === "active").length,memories:memories.length,responses:responseCount};
  const changeTab=(next:Tab)=>{setTab(next);};
  const reveal=(key:Tab)=>{setOpen(!(open && !more && tab===key));setMore(false);setTab(key);onClosePreferences?.();};
  const headerLabel=(key:Tab)=>t(`assistantDesk.${key}`)+(counts[key]>0 ? ` ${counts[key]}` : "");
  const responsesInDock=!!onOpenResponses&&responseState!=="loading"&&(responseCount>0||responseState==="failed");

  const effectiveName=(status?.identity?.name || assistantName || "").trim() || t("superAssistant.role");
  const effectiveModelReady=typeof modelReady==="boolean" ? modelReady : (status?.model?.ready ?? true);
  const activeModelId=(model || status?.model?.model || "").trim();
  const effectiveModelLabel=(modelLabel || (activeModelId && modelLabels?.[activeModelId]) || status?.model?.label || status?.model?.model || activeModelId || "").trim();
  const availableModels=Array.from(new Set([activeModelId, ...(models || [])].filter(Boolean)));
  const canSwitchModelInline=Boolean(effectiveModelReady && onModelChange && availableModels.length > 0);
  const rawWorkspacePath=status?.workspace?.current || workspace || "";
  const effectiveWorkspacePath=isInternalWorkspacePath(rawWorkspacePath) ? "" : rawWorkspacePath;
  const effectiveWorkspaceName=folderBasename(effectiveWorkspacePath);
  const machineHostname=status?.machine?.hostname || t("superAssistant.local");
  const machineMeta=[status?.machine?.os, status?.machine?.arch].filter(Boolean).join(" · ");
  const reportedCounts = status?.counts;
  const totalMemories = Math.max(counts.memories, reportedCounts?.assistant_memories ?? 0)
    + (reportedCounts?.local_memories ?? 0);
  const totalPlans = !loading && !error ? counts.plans : (reportedCounts?.active_plans ?? counts.plans);
  const totalPending = Math.max(responseCount, reportedCounts?.pending_inbox ?? 0);
  const recentActivity: SuperAssistantActivityItem[] =
    Array.isArray(status?.recent_activity) ? status.recent_activity.slice(0, 4) : [];

  const openCardSubpanel=(target:CardView)=>{
    if(target==="responses"&&responsesInDock){
      setUserOpen(false);
      onClosePreferences?.();
      requestAnimationFrame(onOpenResponses!);
      return;
    }
    if(target==="plans"||target==="memories"||target==="responses")setTab(target);
    setMore(target==="preferences");
    setView(target);
    if(target!=="preferences")onClosePreferences?.();
    setUserOpen(true);
  };

  const sessionHeaderActions=<>
    <PageAction
      id="assistant-more"
      data-testid="assistant-more"
      className="assistant-top-action"
      label={t("assistantDesk.preferences")}
      aria-expanded={shown && view === "preferences"}
      aria-controls="assistant-floating-panel"
      onClick={event=>{
        openerRef.current=event.currentTarget;
        event.currentTarget.focus({preventScroll:true});
        if(shown && view === "preferences"){
          closePanel();
        } else {
          setView("preferences");
          setMore(true);
          setUserOpen(true);
        }
      }}
    >
      <Icon name="sliders" size={17}/>
    </PageAction>
    <PageAction
      id="assistant-card-toggle"
      data-testid="assistant-card-toggle"
      className="assistant-top-action"
      label={shown ? t("assistantDesk.collapseCard") : t("assistantDesk.expandCard")}
      aria-expanded={shown}
      aria-controls="assistant-floating-panel"
      onClick={event=>{
        openerRef.current=event.currentTarget;
        event.currentTarget.focus({preventScroll:true});
        if(shown){
          closePanel();
        } else {
          setView("overview");
          setMore(false);
          onClosePreferences?.();
          setUserOpen(true);
        }
      }}
    >
      <Icon name="person" size={18}/>
      {!shown && totalPending > 0 && <span className="assistant-top-count">{totalPending}</span>}
    </PageAction>
    {onToggleRail && <PageAction id="assistant-rail" data-testid="assistant-rail" className="assistant-top-action" label={t("shell.togglePanel")} aria-pressed={railOpen} onClick={onToggleRail}><Icon name="sidebarRight" size={18}/></PageAction>}
  </>;

  const legacyActions=<>
    {tabs.map(key=><PageAction key={key} id={`assistant-tab-${key}`} data-testid={`assistant-tab-${key}`} label={headerLabel(key)}
      className="assistant-top-action" aria-expanded={key==="responses"&&responsesInDock?undefined:shown&&!more&&tab===key} aria-controls={key==="responses"&&responsesInDock?"conversation-responses":"assistant-floating-panel"} onClick={event=>{openerRef.current=event.currentTarget;event.currentTarget.focus({preventScroll:true});if(key==="responses"&&responsesInDock){setOpen(false);onClosePreferences?.();requestAnimationFrame(onOpenResponses!);}else reveal(key);}}>
      <Icon name={key==="plans"?"clock":key==="memories"?"file":"inbox"} size={18}/>
      {(key==="responses"?responseState==="ready":!loading&&!error)&&counts[key]>0&&<span className="assistant-top-count">{counts[key]}</span>}
    </PageAction>)}
    <PageAction id="assistant-more" data-testid="assistant-more" className="assistant-top-action" label={t("assistantDesk.more")} aria-expanded={shown&&more} aria-controls="assistant-floating-panel" onClick={event=>{openerRef.current=event.currentTarget;event.currentTarget.focus({preventScroll:true});setOpen(!(open&&more));setMore(true);}}><Icon name="moreHorizontal" size={19}/></PageAction>
    {onToggleRail && <PageAction id="assistant-rail" data-testid="assistant-rail" className="assistant-top-action" label={t("shell.togglePanel")} aria-pressed={railOpen} onClick={onToggleRail}><Icon name="sidebarRight" size={18}/></PageAction>}
  </>;

  const activeTitle = sessionPanel
    ? view === "overview"
      ? effectiveName
      : view === "preferences"
        ? t("assistantDesk.preferences")
        : view === "memories"
          ? t("assistantDesk.localMemories")
          : view === "plans"
            ? t("assistantDesk.plansAndReminders")
            : t("assistantDesk.pendingReplies")
    : t(more ? "assistantDesk.more" : `assistantDesk.${tab}`);

  const boardContent = (
    <div className="assistant-board-content" hidden={sessionPanel ? (view === "overview" || view === "preferences") : more}>
      <div hidden={floating} className="assistant-desk-tabs" role="tablist" aria-label={t("assistantDesk.workspace")}>
        {tabs.map((key,index)=><button key={key} id={floating?undefined:`assistant-tab-${key}`} data-testid={floating?undefined:`assistant-tab-${key}`} role="tab" aria-selected={tab===key} aria-controls={`assistant-panel-${key}`} tabIndex={tab===key ? 0 : -1}
          onClick={()=>changeTab(key)} onKeyDown={event=>{if(["ArrowLeft","ArrowRight","Home","End"].includes(event.key)){event.preventDefault();const next=tabs[event.key==="Home"?0:event.key==="End"?2:(index+(event.key==="ArrowRight"?1:2))%3];changeTab(next);document.getElementById(`assistant-tab-${next}`)?.focus();}}}>
          {t(`assistantDesk.${key}`)}{(key==="responses" ? responseState==="ready" : !loading&&!error) && counts[key]>0 && <span className={key==="responses" ? "assistant-count needs-response" : "assistant-count"}>{counts[key]}</span>}
        </button>)}
      </div>
      {tabs.map(key=><section key={key} hidden={tab!==key} id={`assistant-panel-${key}`} role="tabpanel" aria-labelledby={`assistant-tab-${key}`} className="assistant-desk-content">
        {key === "responses" ? <>
          {responseState==="loading" && <p role="status">{t("common.loading")}</p>}
          {responseState==="ready" && responseCount===0 && <div className="assistant-empty"><Icon name="inbox" size={24}/><h2>{t("assistantDesk.responsesEmpty")}</h2><p>{t("assistantDesk.responsesHelp")}</p></div>}
          <div className="assistant-responses">{responses}</div>
        </> : <>
          {selection[key] ? <EntryDetail key={typeof selection[key]==="string" ? key+"-new" : (selection[key] as AssistantEntry).id+":"+(selection[key] as AssistantEntry).revision}
            kind={key==="plans" ? "plan" : "memory"} entry={selection[key] === "new" ? undefined : selection[key] as AssistantEntry} onBack={()=>setSelection(previous=>({...previous,[key]:undefined}))}
            onSaved={entry=>{setEntries(rows=>[entry,...rows.filter(row=>row.id!==entry.id)]);setSelection(previous=>({...previous,[key]:entry}));void refreshStatus();}}
            onDeleted={entry=>{setEntries(rows=>rows.filter(row=>row.id!==entry.id));setSelection(previous=>({...previous,[key]:undefined}));void refreshStatus();}}/> : loading ? <p role="status" className="assistant-notice">{t("common.loading")}</p> : error ? <div className="assistant-notice" role="alert"><p>{t("assistantDesk.loadFailed")}</p><button className="btn" onClick={()=>void refresh()}>{t("common.refresh")}</button></div> : <>
            <div className="assistant-local-toolbar">{key==="plans" ? <div className="assistant-list-filter"><button aria-pressed={!history} onClick={()=>setHistory(false)}>{t("assistantDesk.upcoming")}</button><button aria-pressed={history} onClick={()=>setHistory(true)}>{t("assistantDesk.ended")}</button></div> : <span className="assistant-entry-meta">{t("assistantDesk.memoryCaption")}</span>}
              <div className="assistant-form-actions"><button className="assistant-text-button" aria-label={t("common.refresh")} title={t("common.refresh")} onClick={()=>void refresh()}><Icon name="refresh" size={14}/></button><button className="assistant-text-button" onClick={()=>setSelection(previous=>({...previous,[key]:"new"}))}><Icon name="plus" size={14}/>{t("assistantDesk.add")}</button></div></div>
            {(key==="plans" ? plans : memories).length ? <div className="assistant-entry-list">{(key==="plans" ? plans : memories).map(entry=><button className="assistant-entry-row" key={entry.id} onClick={()=>setSelection(previous=>({...previous,[key]:entry}))}>
              <span className="assistant-entry-row-main"><strong>{entry.title}</strong><small>{key==="plans" ? (entry.due_at ? dateText(entry.due_at,i18n.resolvedLanguage) : t("assistantDesk.noDate")) + " · " + t(`assistantDesk.${entry.status}`) : entry.content || t("assistantDesk.manualMemory")}</small></span><Icon name="chevronRight" size={14}/>
            </button>)}</div> : <div className="assistant-empty"><Icon name={key==="plans" ? "clock" : "file"} size={24}/><h2>{t(key==="plans" ? history ? "assistantDesk.historyEmpty" : "assistantDesk.plansEmpty" : "assistantDesk.memoriesEmpty")}</h2><p>{t(key==="plans" ? "assistantDesk.plansHelp" : "assistantDesk.memoriesHelp")}</p></div>}
            <p className="assistant-desk-footnote">{t(key==="plans" ? "assistantDesk.planScope" : "assistantDesk.memoryScope")}</p>
          </>}
        </>}
      </section>)}
    </div>
  );

  return <>
    {floating&&visible&&(sessionPanel ? (actionsTarget&&createPortal(sessionHeaderActions,actionsTarget)) : <PageActions>{legacyActions}</PageActions>)}
    {floating&&dialog&&shown&&<button className={"assistant-sheet-backdrop"+(sessionPanel?" assistant-session-backdrop":"")} data-panel-backdrop="assistant-overview" aria-hidden="true" tabIndex={-1} onClick={closePanel}/>}
    <aside ref={panelRef} id="assistant-floating-panel" className={`assistant-workspace${sessionPanel?" assistant-session-panel"+(narrow?" is-narrow":""):floating?" assistant-floating":""}`} hidden={!visible||(floating&&!shown)} role={dialog&&shown?"dialog":undefined} aria-modal={dialog&&shown?true:undefined} tabIndex={dialog?-1:undefined} aria-label={activeTitle}>
      {sessionPanel ? (
        <div className={`assistant-status-card${view === "overview" ? " is-overview" : ""}`} data-testid="assistant-status-card">
          {view === "overview" ? (
            <>
              <div className="assistant-card-header">
                <div className="assistant-card-identity">
                  <span className="assistant-card-mark" aria-hidden="true">
                    <BrandMark size={28} mode={running ? "working" : "static"} variant="ink" cropped accentCore />
                  </span>
                  <div className="assistant-card-identity-text">
                    <strong title={effectiveName}>{effectiveName}</strong>
                    <span className="assistant-status-pill" data-testid="assistant-status-pill">
                      <span
                        className={`assistant-status-dot ${running ? "is-working" : !effectiveModelReady ? "is-warn" : "is-ready"}`}
                        aria-hidden="true"
                      />
                      {t(running ? "assistantDesk.statusThinking" : !effectiveModelReady ? "assistantDesk.statusModelNeeded" : "assistantDesk.statusReady")}
                    </span>
                  </div>
                </div>
                <button
                  type="button"
                  className="assistant-card-icon-btn"
                  aria-label={t("common.close")}
                  title={t("assistantDesk.collapseCard")}
                  onClick={closePanel}
                >
                  <Icon name="x" size={14} />
                </button>
              </div>

              <div className="assistant-card-body hairline-scroll">
                <section className="assistant-card-section" data-testid="assistant-machine-block">
                  <div
                    className="assistant-card-group"
                    onKeyDownCapture={(event) => {
                      if (modelPickerOpen && event.key === "Escape") {
                        event.preventDefault();
                        event.stopPropagation();
                        setModelPickerOpen(false);
                        modelTriggerRef.current?.focus({ preventScroll: true });
                      }
                    }}
                  >
                    <div className="assistant-card-row" title={machineMeta || undefined}>
                      <span className="assistant-card-row-key">
                        <Icon name="laptop" size={14} />
                        <span className="assistant-card-row-label">{machineHostname}</span>
                      </span>
                      <span className="assistant-card-badge">{t("assistantDesk.runningLocally")}</span>
                    </div>

                    <button
                      ref={modelTriggerRef}
                      type="button"
                      className="assistant-card-row is-clickable"
                      data-testid="assistant-card-model"
                      aria-expanded={canSwitchModelInline ? modelPickerOpen : undefined}
                      title={effectiveModelLabel || undefined}
                      onClick={() => {
                        if (canSwitchModelInline) {
                          setModelPickerOpen((v) => !v);
                        } else {
                          onConfigureModel?.();
                        }
                      }}
                      disabled={running || (!canSwitchModelInline && !onConfigureModel)}
                    >
                      <span className="assistant-card-row-key">
                        <span className="assistant-card-row-muted">{t("assistantDesk.model")}</span>
                      </span>
                      <span className={`assistant-card-row-val${!effectiveModelReady ? " is-warn" : ""}`}>
                        <span className="truncate">
                          {effectiveModelReady && effectiveModelLabel
                            ? formatModelDisplay(effectiveModelLabel)
                            : t("assistantDesk.modelUnconfiguredAction")}
                        </span>
                        <Icon
                          name={canSwitchModelInline ? "chevronDown" : "chevronRight"}
                          size={13}
                          className={canSwitchModelInline && modelPickerOpen ? "assistant-chevron-open" : undefined}
                        />
                      </span>
                    </button>

                    {canSwitchModelInline && modelPickerOpen && (
                      <div className="assistant-model-picker" data-testid="assistant-model-picker" role="menu">
                        {availableModels.map((m) => {
                          const raw = modelLabels?.[m] || m;
                          const label = formatModelDisplay(raw);
                          const selected = m === activeModelId;
                          return (
                            <button
                              key={m}
                              type="button"
                              role="menuitemradio"
                              aria-checked={selected}
                              className={`assistant-model-option${selected ? " is-selected" : ""}`}
                              data-testid={`assistant-model-opt-${m}`}
                              onClick={() => {
                                onModelChange?.(m);
                                setModelPickerOpen(false);
                              }}
                            >
                              <span className="truncate">{label}</span>
                              {selected && <span className="assistant-model-check" aria-hidden="true">✓</span>}
                            </button>
                          );
                        })}
                        {onConfigureModel && (
                          <button
                            type="button"
                            className="assistant-model-manage"
                            data-testid="assistant-card-manage-models"
                            onClick={() => {
                              setModelPickerOpen(false);
                              onConfigureModel();
                            }}
                          >
                            <span>{t("composer.manageModels")}</span>
                            <Icon name="chevronRight" size={12} />
                          </button>
                        )}
                      </div>
                    )}

                    {effectiveWorkspaceName && (
                      <div className="assistant-card-row" title={effectiveWorkspacePath || undefined}>
                        <span className="assistant-card-row-key">
                          <span className="assistant-card-row-muted">{t("assistantDesk.workspaceLabel")}</span>
                        </span>
                        <span className="assistant-card-row-val">
                          <Icon name="folder" size={13} />
                          <span className="truncate">{effectiveWorkspaceName}</span>
                        </span>
                      </div>
                    )}
                  </div>
                </section>

                <section className="assistant-card-section" data-testid="assistant-quick-sections">
                  <div className="assistant-card-nav">
                    <button
                      type="button"
                      className="assistant-card-nav-row"
                      data-testid="assistant-nav-memories"
                      onClick={() => openCardSubpanel("memories")}
                    >
                      <Icon name="file" size={15} className="assistant-card-nav-icon" />
                      <span className="assistant-card-nav-label">{t("assistantDesk.localMemories")}</span>
                      <span className="assistant-card-nav-count">{totalMemories}</span>
                      <Icon name="chevronRight" size={13} className="assistant-card-nav-chevron" />
                    </button>

                    <button
                      type="button"
                      className="assistant-card-nav-row"
                      data-testid="assistant-nav-plans"
                      onClick={() => openCardSubpanel("plans")}
                    >
                      <Icon name="clock" size={15} className="assistant-card-nav-icon" />
                      <span className="assistant-card-nav-label">{t("assistantDesk.plansAndReminders")}</span>
                      <span className="assistant-card-nav-count">{totalPlans}</span>
                      <Icon name="chevronRight" size={13} className="assistant-card-nav-chevron" />
                    </button>

                    <button
                      type="button"
                      className="assistant-card-nav-row"
                      data-testid="assistant-nav-responses"
                      onClick={() => openCardSubpanel("responses")}
                    >
                      <Icon name="inbox" size={15} className="assistant-card-nav-icon" />
                      <span className="assistant-card-nav-label">{t("assistantDesk.pendingReplies")}</span>
                      <span className={`assistant-card-nav-count${totalPending > 0 ? " is-accent" : ""}`}>{totalPending}</span>
                      <Icon name="chevronRight" size={13} className="assistant-card-nav-chevron" />
                    </button>
                  </div>
                </section>

                {recentActivity.length > 0 && (
                  <section className="assistant-card-section" data-testid="assistant-recent-activity">
                    <h3 className="assistant-card-section-title">{t("assistantDesk.recentActivity")}</h3>
                    <div className="assistant-card-activity">
                      {recentActivity.map((item) => {
                        const when = formatActivityTime(item.updated_at, i18n.resolvedLanguage);
                        return (
                          <div key={`${item.kind}:${item.id}`} className="assistant-card-activity-row">
                            <Icon name={activityIcon(item.kind)} size={13} className="assistant-card-activity-icon" />
                            <div className="assistant-card-activity-main">
                              <span className="assistant-card-activity-title" title={item.title}>{item.title}</span>
                              {when && <span className="assistant-card-activity-meta">{when}</span>}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </section>
                )}
              </div>

              <div className="assistant-card-footer">
                <button
                  type="button"
                  className="assistant-card-footer-btn"
                  data-testid="assistant-card-settings"
                  onClick={() => openCardSubpanel("preferences")}
                >
                  <Icon name="sliders" size={14} />
                  <span>{t("assistantDesk.settingsAndRename")}</span>
                  <Icon name="chevronRight" size={13} className="assistant-card-nav-chevron" />
                </button>
              </div>
            </>
          ) : (
            <div className="assistant-panel-heading">
              <button
                type="button"
                className="assistant-card-back"
                data-testid="assistant-card-back"
                onClick={() => {
                  setView("overview");
                  setMore(false);
                  onClosePreferences?.();
                }}
              >
                <Icon name="arrowLeft" size={14} />
                <span>{t("assistantDesk.backOverview")}</span>
              </button>
              <h2>{activeTitle}</h2>
              <button
                type="button"
                className="assistant-card-icon-btn"
                aria-label={t("common.close")}
                onClick={closePanel}
              >
                <Icon name="x" size={14} />
              </button>
            </div>
          )}

          <div className="assistant-preferences" hidden={view !== "preferences"}>{preferences}</div>
          {boardContent}
        </div>
      ) : (
        <>
          {floating && <div className="assistant-panel-heading"><h2>{activeTitle}</h2><button className="assistant-text-button" aria-label={t("common.close")} onClick={closePanel}><Icon name="x" size={16}/></button></div>}
          <div className="assistant-preferences" hidden={!more}>{preferences}</div>
          {boardContent}
        </>
      )}
    </aside>
  </>;
}

export function AssistantEntryState({name,state,onRetry,task,children}:{name:string;state:"loading"|"unavailable"|"needs-name"|"error";onRetry:()=>void;task?:boolean;children?:ReactNode}) {
  const {t}=useTranslation();
  if(task || state==="needs-name")return <>{children}</>;
  const error=state==="error";
  return <PageShell testId="assistant-entry-state"><PageTitle>{name}</PageTitle>
    <div className="assistant-empty" role={error?"alert":"status"}><p>{t(state==="unavailable"?"superAssistant.accountUnavailable":error?"superAssistant.openError":"common.loading")}</p>
      {error&&<button className="btn" onClick={onRetry}>{t("common.retry")}</button>}
    </div>
  </PageShell>;
}

export interface AssistantSessionPanelProps {
  scope:string;
  assistantName?:string;
  running?:boolean;
  modelReady?:boolean;
  model?:string;
  models?:string[];
  modelLabels?:Record<string, string>;
  modelLabel?:string;
  onModelChange?:(model:string)=>void;
  workspace?:string;
  onConfigureModel?:()=>void;
  preferences:ReactNode;
  responses:ReactNode;
  responseCount:number;
  onOpenResponses?:()=>void;
  responseState:"loading"|"failed"|"ready";
  phoneReturnKey?:number;
  onClosePreferences?:()=>void;
  onPreferencesVisibilityChange?:(visible:boolean)=>void;
  actionsTarget:HTMLElement|null;
  visible:boolean;
  railOpen:boolean;
}

/** Assistant-specific content in the shared conversation's auxiliary slot.
 * It never wraps the conversation, composer or shared browser. Closing hides the
 * same workspace so its forms survive; changing account/assistant resets it. */
export function AssistantSessionPanel(props:AssistantSessionPanelProps) {
  return <AssistantWorkspace key={props.scope} {...props} floating sessionPanel/>;
}
