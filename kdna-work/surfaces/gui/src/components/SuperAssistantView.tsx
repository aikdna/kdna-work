import { useEffect, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import {
  DEFAULT_PRODUCT_CAPABILITIES,
  getAssistantSessions,
  getPersonalMemory,
  libraryAssets,
  libraryPersonalAssets,
  type CompanionEdgeCapability,
  type SuperAssistantIdentity,
  type SuperAssistantSnapshot,
} from "../api";
import type { SessionInfo } from "../types";
import { parseSessionTimestamp } from "../timestamps";
import { displaySessionTitle } from "../humanize";
import { setLanguage } from "../i18n";
import { PageShell, PageTitle } from "./PageShell";
import { BrandMark } from "./BrandMark";
import { Icon } from "./Icon";
import "./SuperAssistantView.css";
import "./Onboarding.css";
import type { AssistantPhoneRequests } from "../useAssistantPhoneRequests";
import type { AssistantTaskRecovery } from "./AssistantTaskDetail";
import type { AssistantModelConfiguration } from "../useAssistantModelSetup";
import { AssistantTaskView } from "./AssistantTaskDetail";
import { AssistantPhoneContact } from "./AssistantPhoneContact";
import {AssistantProjectAuthorities} from "./AssistantProjectAuthorities";

type SaveName = (name: string, id?: string) => Promise<SuperAssistantIdentity>;

type LiveContextState = {
  loading: boolean;
  memoryCount: number;
  soulActive: boolean;
  domainCount: number;
};

function useSuperAssistantLiveContext(enabled: boolean): LiveContextState {
  const [state, setState] = useState<LiveContextState>({
    loading: false,
    memoryCount: 0,
    soulActive: false,
    domainCount: 0,
  });
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    setState((prev) => ({ ...prev, loading: true }));
    void Promise.allSettled([
      getPersonalMemory(),
      libraryAssets(),
      libraryPersonalAssets(),
    ]).then(([memRes, pubRes, protRes]) => {
      if (!alive) return;
      const memList =
        memRes.status === "fulfilled" && Array.isArray(memRes.value)
          ? memRes.value
          : [];
      const pubList =
        pubRes.status === "fulfilled" && pubRes.value?.ok && Array.isArray(pubRes.value.assets)
          ? pubRes.value.assets
          : [];
      const protList =
        protRes.status === "fulfilled" && protRes.value?.ok && Array.isArray(protRes.value.assets)
          ? protRes.value.assets
          : [];
      const allAssets = [...pubList, ...protList];
      const soulActive = allAssets.some(
        (a) => a.soul === true || (a.asset_id || "").toLowerCase().includes(":soul"),
      );
      const domainCount = pubList.filter((a) => a.state === "enabled" && !a.soul).length;
      setState({
        loading: false,
        memoryCount: memList.length,
        soulActive,
        domainCount,
      });
    });
    return () => {
      alive = false;
    };
  }, [enabled]);
  return state;
}

export function AssistantPreferences({settingsRef,phoneOpen=false,snapshot,onSave,phoneRequests,configuration,onRefreshModel,onConfigureModel,onPrepareTask,onKeepDraft,onOpenInbox,onOpenMemorySettings,onOpenKdnaLibrary,companionEdge=DEFAULT_PRODUCT_CAPABILITIES.companion_edge}: {
  settingsRef?:(node:HTMLDivElement|null)=>void;phoneOpen?:boolean;snapshot:SuperAssistantSnapshot|null;onSave:SaveName;phoneRequests:AssistantPhoneRequests;
  configuration:AssistantModelConfiguration;onRefreshModel:()=>void;onOpenInbox?:(id:string,taskId?:string)=>void;
  onOpenMemorySettings?:()=>void;onOpenKdnaLibrary?:()=>void;
  companionEdge?:CompanionEdgeCapability;
} & AssistantTaskRecovery) {
  const {t}=useTranslation();
  const [authoritiesOpen,setAuthoritiesOpen]=useState(false);
  const [contextOpen,setContextOpen]=useState(false);
  const liveCtx = useSuperAssistantLiveContext(contextOpen);
  const showPhoneContact = Boolean(companionEdge.show_assistant_phone_tab);
  return <>
    <div ref={settingsRef}/>
    <details onToggle={event=>setAuthoritiesOpen(event.currentTarget.open)}><summary>{t("assistantDesk.projectAuthorities")}</summary>{authoritiesOpen&&<AssistantProjectAuthorities key={snapshot?.context}/>}</details>
    <details><summary>{t("superAssistant.identity")}</summary><AssistantNameForm identity={snapshot?.identity} onSave={onSave}/><p>{t("superAssistant.permissionsHelp")}</p></details>
    {showPhoneContact && (
      <details open={phoneOpen || undefined}><summary>{t("superAssistant.phone")}</summary><AssistantPhoneContact name={snapshot?.identity?.name || ""} requests={phoneRequests} configuration={configuration} onRefreshModel={onRefreshModel} onConfigureModel={onConfigureModel} onPrepareTask={onPrepareTask} onKeepDraft={onKeepDraft} onOpenInbox={onOpenInbox}/></details>
    )}
    <details onToggle={event=>setContextOpen(event.currentTarget.open)} data-testid="assistant-live-context-details">
      <summary>{t("assistantDesk.privateKdna")}</summary>
      <p>{t("assistantDesk.privateKdnaHelp")}</p>
      <div className="mt-2 space-y-2 text-caption" data-testid="assistant-live-context-summary">
        <div>
          <strong>{t("superAssistant.soulLiveTitle")}</strong>
          <p className="text-muted">{liveCtx.soulActive ? t("superAssistant.soulLiveActive") : t("superAssistant.soulLiveEmpty")}</p>
        </div>
        <div>
          <strong>{t("superAssistant.memoryLiveTitle")}</strong>
          <p className="text-muted">{liveCtx.memoryCount > 0 ? t("superAssistant.memoryLiveCount", { count: liveCtx.memoryCount }) : t("superAssistant.memoryLiveEmpty")}</p>
        </div>
        <div>
          <strong>{t("superAssistant.domainLiveTitle")}</strong>
          <p className="text-muted">{t("superAssistant.domainLiveCount", { count: liveCtx.domainCount })}</p>
        </div>
        <div className="flex flex-wrap gap-2 pt-1">
          {onOpenMemorySettings && (
            <button type="button" className="btn" onClick={onOpenMemorySettings}>{t("superAssistant.memoryManageAction")}</button>
          )}
          {onOpenKdnaLibrary && (
            <button type="button" className="btn" onClick={onOpenKdnaLibrary}>{t("superAssistant.openLibraryAction")}</button>
          )}
        </div>
      </div>
    </details>
  </>;
}

export function AssistantNameForm({ identity, onSave, onDone, minimal = false }: {
  identity?: SuperAssistantIdentity | null; onSave: SaveName; onDone?: () => void; minimal?: boolean;
}) {
  const { t } = useTranslation();
  const [name, setName] = useState(identity?.name || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const trimmed = name.trim();
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || !trimmed) return;
    setBusy(true); setError(false);
    try { await onSave(trimmed, identity?.id); onDone?.(); }
    catch { setError(true); }
    finally { setBusy(false); }
  };
  return <form onSubmit={submit} className={minimal ? "assistant-name-form is-minimal" : "assistant-name-form"}>
    <label htmlFor="assistant-name" className="sr-only">{t("superAssistant.nameLabel")}</label>
    <div className="assistant-name-bar">
      <input id="assistant-name" autoFocus={!identity} value={name} maxLength={48} autoComplete="off"
        placeholder={t("superAssistant.namePlaceholder")}
        onChange={(event) => setName(event.target.value)} disabled={busy} required />
      <button
        type="submit"
        className={minimal ? "assistant-name-submit is-icon" : "assistant-name-submit"}
        aria-label={minimal ? (busy ? t("common.loading") : t("superAssistant.confirmName")) : undefined}
        disabled={busy || !trimmed}
      >
        {minimal ? <Icon name="arrowLeft" size={16} className="assistant-name-arrow" /> : (busy ? t("common.loading") : identity ? t("common.save") : t("superAssistant.confirmName"))}
      </button>
    </div>
    {error && <p role="alert" className="assistant-name-error">{t("superAssistant.saveError")}</p>}
  </form>;
}

export function SuperAssistantNaming({
  onSave,
  onDone,
  showProgress = true,
}: {
  onSave: SaveName;
  onDone: () => void;
  showProgress?: boolean;
}) {
  const { t, i18n } = useTranslation();
  const isZh = !(i18n?.resolvedLanguage || i18n?.language || "zh").toLowerCase().startsWith("en");
  return <div className="ob-screen assistant-naming" role="dialog" aria-modal="true" aria-labelledby="assistant-naming-title">
    <div className="ob-topbar" data-tauri-drag-region>
      <button
        type="button"
        className="ob-lang-btn"
        onClick={() => setLanguage(isZh ? "en" : "zh")}
      >
        {isZh ? "English" : "中文"}
      </button>
    </div>
    <div className="ob-stage assistant-naming-content">
      <div className="ob-mark assistant-naming-mark" aria-hidden="true">
        <BrandMark size={164} mode="ambient" variant="ink" cropped accentCore />
      </div>
      <p className="ob-eyebrow">{t("onboarding.welcome")}</p>
      <h1 id="assistant-naming-title" className="ob-title">{t("superAssistant.namingTitle")}</h1>
      <AssistantNameForm onSave={onSave} onDone={onDone} minimal />
    </div>
    {showProgress && (
      <footer className="ob-progress-footer" aria-label={t("onboarding.progressAria")}>
        <div className="ob-progress-track" data-testid="naming-progress">
          <span className="ob-progress-seg is-active" />
          <span className="ob-progress-seg" />
          <span className="ob-progress-seg" />
        </div>
        <span className="ob-progress-label">
          1 / 3 · {t("onboarding.stepName")}
        </span>
      </footer>
    )}
  </div>;
}

export function SuperAssistantView({ snapshot, loading, error, onRetry, onSave, onNewConversation, onStartAssistant, onResumeAssistant, onOpenInbox, onOpenMemorySettings, onOpenKdnaLibrary, openError, phoneRequests, taskId, onCloseTask, initialTab, configuration, onRefreshModel, onConfigureModel, onPrepareTask, onKeepDraft, companionEdge = DEFAULT_PRODUCT_CAPABILITIES.companion_edge }: {
  snapshot: SuperAssistantSnapshot | null; loading: boolean; error: boolean;
  onRetry: () => void; onSave: SaveName; onNewConversation: () => void;
  onStartAssistant?: () => void; onResumeAssistant?: (id: string, workspace: string, agent: string) => void;
  onOpenInbox?: (id: string, taskId?: string) => void;
  onOpenMemorySettings?: () => void;
  onOpenKdnaLibrary?: () => void;
  taskId?: string | null; onCloseTask?: () => void; openError?: boolean; phoneRequests: AssistantPhoneRequests;
  initialTab?: string; configuration?: AssistantModelConfiguration; onRefreshModel?: () => void;
  companionEdge?: CompanionEdgeCapability;
} & AssistantTaskRecovery) {
  const { t } = useTranslation();
  const showPhoneTab = Boolean(companionEdge.show_assistant_phone_tab);
  const resolveTab = (candidate?: string) => {
    const chosen = candidate || "conversation";
    return chosen === "phone" && !showPhoneTab ? "conversation" : chosen;
  };
  const [tab, setTab] = useState(() => resolveTab(initialTab));
  useEffect(() => {
    if (initialTab) setTab(resolveTab(initialTab));
  }, [initialTab, showPhoneTab]);
  useEffect(() => {
    if (!showPhoneTab && tab === "phone") setTab("conversation");
  }, [showPhoneTab, tab]);
  const identity = snapshot?.identity;
  const liveCtx = useSuperAssistantLiveContext(Boolean(identity));
  const [history, setHistory] = useState<SessionInfo[]>([]);
  const [historyError, setHistoryError] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  useEffect(() => {
    let active = true;
    setHistory([]); setHistoryError(false);
    if (tab === "history" && snapshot?.capabilities?.conversation) {
      setHistoryLoading(true);
      getAssistantSessions().then((rows) => { if (active) setHistory(rows); })
        .catch(() => { if (active) setHistoryError(true); }).finally(() => { if(active) setHistoryLoading(false); });
    }
    return () => { active = false; };
  }, [tab, snapshot?.context, snapshot?.capabilities?.conversation]);
  const visibleTabs = showPhoneTab
    ? ["conversation", "history", "memory", "judgment", "phone", "identity"]
    : ["conversation", "history", "memory", "judgment", "identity"];
  return <PageShell testId="super-assistant-page" width="max-w-4xl"><div className="assistant-page">
    <header className="assistant-page-header">
      <span className="assistant-monogram" aria-hidden="true">{identity?.name.slice(0, 1) || <BrandMark size={26} mode="static" variant="plate" />}</span>
      <div><PageTitle>{identity?.name || t("superAssistant.role")}</PageTitle><p>{t("superAssistant.role")} · {t("superAssistant.local")}</p></div>
    </header>
    {loading ? <p role="status" className="assistant-section">{t("common.loading")}</p> :
      error ? <div className="assistant-section"><p role="alert">{t("superAssistant.loadError")}</p><button className="btn mt-4" onClick={onRetry}>{t("common.refresh")}</button></div> :
      !snapshot?.authenticated ? <div className="assistant-section"><h2>{t("superAssistant.signInTitle")}</h2><p>{t("superAssistant.signInHelp")}</p></div> :
      !identity ? <div className="assistant-section"><AssistantNameForm onSave={onSave} /></div> : <>
      <nav className="assistant-tabs" aria-label={t("superAssistant.sections")}>
        {visibleTabs.map((key) => <button key={key}
          type="button" aria-current={(taskId && showPhoneTab ? key === "phone" : tab === key) ? "page" : undefined}
          onClick={() => { onCloseTask?.(); setTab(key); }}>{t(`superAssistant.${key}`)}</button>)}
      </nav>
      {taskId ? <AssistantTaskView key={taskId} taskId={taskId} onBack={() => { onCloseTask?.(); setTab(showPhoneTab ? "phone" : "conversation"); }} onOpenInbox={onOpenInbox} onConfigureModel={onConfigureModel} onPrepareTask={onPrepareTask} onKeepDraft={onKeepDraft}/> : <section className="assistant-section" key={tab}>
        {openError && <p role="alert">{t("superAssistant.openError")}</p>}
        {tab === "conversation" && (snapshot?.capabilities?.conversation ? <>
          <h2>{t("superAssistant.conversationReady")}</h2>
          <p>{t("superAssistant.attendedScope")}</p>
          <button className="btn btn-primary mt-6" onClick={onStartAssistant}>{t("superAssistant.startConversation")}</button>
        </> : <>
          <h2>{t("superAssistant.conversationPending")}</h2>
          <p>{t("superAssistant.conversationHelp")}</p>
          <button className="btn mt-6" onClick={onNewConversation}>{t("superAssistant.newConversation")}</button>
        </>)}
        {tab === "history" && (snapshot?.capabilities?.conversation ? <>
          {historyError && <p role="alert">{t("superAssistant.openError")}</p>}
          {historyLoading && <p role="status">{t("common.loading")}</p>}
          {!historyLoading && !historyError && !history.length && <p>{t("superAssistant.historyEmpty")}</p>}
          <div className="assistant-history">{history.map((row) => {
            const timestamp = parseSessionTimestamp(row.updated_at);
            return <button key={row.session_id} className="assistant-history-row"
            onClick={() => onResumeAssistant?.(row.session_id, row.workspace, row.agent)}>
            <span>{displaySessionTitle(row.title, t)}</span>
            <time>{Number.isFinite(timestamp) ? new Date(timestamp).toLocaleString() : ""}</time>
          </button>; })}</div>
        </> : <><h2>{t("superAssistant.historyPending")}</h2><p>{t("superAssistant.historyHelp")}</p></>)}
        {tab === "phone" && showPhoneTab && <AssistantPhoneContact key={snapshot.context} name={identity.name} onOpenInbox={onOpenInbox} requests={phoneRequests} configuration={configuration || {state:"unknown"}} onRefreshModel={onRefreshModel || (() => {})} onConfigureModel={onConfigureModel} onPrepareTask={onPrepareTask} onKeepDraft={onKeepDraft} />}
        {tab === "memory" && (
          <div className="space-y-4" data-testid="super-assistant-memory-live">
            <h2>{t("superAssistant.memoryLiveTitle")}</h2>
            <p>
              {liveCtx.memoryCount > 0
                ? t("superAssistant.memoryLiveCount", { count: liveCtx.memoryCount })
                : t("superAssistant.memoryLiveEmpty")}
            </p>
            <p className="text-muted text-caption">{t("superAssistant.memoryHelp")}</p>
            {onOpenMemorySettings && (
              <button type="button" className="btn mt-2" onClick={onOpenMemorySettings}>
                {t("superAssistant.memoryManageAction")}
              </button>
            )}
          </div>
        )}
        {tab === "judgment" && (
          <div className="space-y-4" data-testid="super-assistant-judgment-live">
            <div>
              <h2>{t("superAssistant.soulLiveTitle")}</h2>
              <p>{liveCtx.soulActive ? t("superAssistant.soulLiveActive") : t("superAssistant.soulLiveEmpty")}</p>
            </div>
            <div>
              <h2>{t("superAssistant.domainLiveTitle")}</h2>
              <p>{t("superAssistant.domainLiveCount", { count: liveCtx.domainCount })}</p>
            </div>
            <p className="text-muted text-caption">{t("superAssistant.judgmentHelp")}</p>
            {onOpenKdnaLibrary && (
              <button type="button" className="btn mt-2" onClick={onOpenKdnaLibrary}>
                {t("superAssistant.openLibraryAction")}
              </button>
            )}
          </div>
        )}
        {tab === "identity" && <>
          <h2>{t("superAssistant.identity")}</h2>
          <AssistantNameForm key={identity.id} identity={identity} onSave={onSave} />
          <div className="assistant-scope">
            <h2>{t("superAssistant.permissions")}</h2>
            <p>{t("superAssistant.permissionsHelp")}</p>
            <div className="mt-4 space-y-2 text-caption" data-testid="super-assistant-identity-context">
              <p><strong>{t("superAssistant.soulLiveTitle")}:</strong> {liveCtx.soulActive ? t("superAssistant.soulLiveActive") : t("superAssistant.soulLiveEmpty")}</p>
              <p><strong>{t("superAssistant.memoryLiveTitle")}:</strong> {liveCtx.memoryCount > 0 ? t("superAssistant.memoryLiveCount", { count: liveCtx.memoryCount }) : t("superAssistant.memoryLiveEmpty")}</p>
              <p><strong>{t("superAssistant.domainLiveTitle")}:</strong> {t("superAssistant.domainLiveCount", { count: liveCtx.domainCount })}</p>
            </div>
          </div>
        </>}
      </section>}
    </>}
  </div></PageShell>;
}
