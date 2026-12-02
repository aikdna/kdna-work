import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { Attachment } from "../types";
import { releaseKdnaSelection } from "../tauri";
import { PageBack, PageTitle } from "./PageShell";
import { Icon, type IconName } from "./Icon";
import { Composer, type ComposerDraft } from "./Composer";
import { LineIllustration } from "./LineIllustration";
import { KdnaFileCollection } from "./KdnaFileCollection";
import { KdnaLibraryView, KdnaReaderView } from "./KdnaLibraryViews";
import { getStudioExamples } from "./KdnaStudioExamples";
import { KdnaWelcomeHome } from "./KdnaWelcomeHome";
import { KdnaDomainsView } from "./KdnaDomainsView";
import { KdnaInsightsView } from "./KdnaInsightsView";
import type { KdnaDomain, KdnaInsightDraft, KdnaNavigationView } from "./KdnaNavigationModel";
import { KdnaStudio } from "./KdnaStudio";
import { KdnaJourney } from "./KdnaJourney";
import { KdnaRealLibrarySection } from "./KdnaRealLibrary";
import {
  KdnaReaderTabs,
  descriptorFileName,
  descriptorInitialTitle,
  descriptorTabKey,
  readRecentShelf,
  recordRecentShelf,
  removeRecentShelf,
  type ExternalReaderOpenInput,
  type ReaderRevisionContext,
  type ReaderSourceDescriptor,
  type ReaderTabItem,
  type RecentShelfItem,
  type StartTaskJudgmentOptions,
} from "./KdnaEmbeddedReader";
import { kdnaCreateExtract, libraryAssets, libraryAuthorCreate, libraryAuthorRevise, type LibraryAssetEntry, type LibraryAuthorCreateResult, type LibraryAuthorReviseResult, type RealSaveResult } from "../api";
import { listPersistedDomains, updatePersistedDomain, type AssetTaskRerunPayload } from "../api/kdnaFeedback";
import { ensureWorkAssetId, findExistingAsset, mapAuthorCreateFailure, mapAuthorCreateSuccess, mapRevisionFailure, mapRevisionSuccess, newWorkAssetId, receiptFromResult } from "./KdnaRealSave";
import type { JourneyPreviewController } from "./KdnaJourneyPreview";
import { getJourneyUi } from "../locales/kdnaJourneyUi";
import type { PersonalSaveReceipt, StudioDocument, StudioEntry, StudioMaterialReview, StudioRevisionDocument, StudioSession } from "./KdnaStudioTypes";
import { KdnaPersonalSection } from "./KdnaPersonalSection";
import { KdnaPersonalSavePanel } from "./KdnaPersonalSavePanel";
import { nextPersonalVersion, protectedEntry } from "./KdnaPersonalCopy";
import "./KdnaStudio.css";
import "./KdnaPageIntro.css";
import "./KdnaPersonal.css";

export type KdnaWorkspaceRequest = { key: number; path?: string; documentId?: string; view?: KdnaNavigationView };
type View = KdnaNavigationView | "home" | "create-input" | "studio" | "detail" | "files" | "real-detail" | "personal-save";
type PersonalDraft = {
  document: StudioDocument;
  origin: "journey" | "studio";
  sessionId?: string;
  existing?: PersonalSaveReceipt;
  existingEntry?: LibraryAssetEntry;
  returnView: View;
  returnJourney: boolean;
};
const STARTS: {id: StudioEntry; icon: IconName}[] = [
  {id: "materials", icon: "folder"}, {id: "personal", icon: "pencil"},
  {id: "interview", icon: "chat"}, {id: "research", icon: "search"},
];
const cloneDocument = (doc: StudioDocument): StudioDocument => ({...doc, domains:doc.domains ? [...doc.domains] : undefined, issues: doc.issues.map(issue => ({...issue})), changes: [...doc.changes], realSave: doc.realSave ? {...doc.realSave} : undefined, personalSave: doc.personalSave ? {...doc.personalSave} : undefined});

/** A local, explicitly labelled interface preview. Protocol creation/adoption remains separate. */
export function KdnaWorkspace({
  active,
  assetRequest,
  externalOpenRequest,
  onExternalOpenHandled,
  openLibraryKey = 0,
  onAssetOpened,
  onViewChange,
  journey,
  ownerId = "",
  onStartTask,
  onRerunTask,
  onOpenLegacyBrowse,
}: {
  journey?: JourneyPreviewController;
  onViewChange?: (view: string) => void;
  active: boolean;
  assetRequest?: KdnaWorkspaceRequest;
  externalOpenRequest?: { key: number; files: ExternalReaderOpenInput[] };
  onExternalOpenHandled?: (key: number) => void;
  openLibraryKey?: number;
  onAssetOpened?: (asset: { path: string; name: string }) => void;
  ownerId?: string;
  onStartTask?: (asset: { path: string; name: string }, options?: StartTaskJudgmentOptions) => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
  onOpenLegacyBrowse?: () => void;
}) {
  const {t, i18n} = useTranslation();
  const journeyUi = getJourneyUi(i18n.language);
  const [journeyOpen, setJourneyOpen] = useState(false);
  const showJourney = journeyOpen && !!journey?.ready;
  const contentActive = active && !showJourney;
  const [view, setView] = useState<View>("home");
  const [domains, setDomains] = useState<KdnaDomain[]>([]);
  const [creationDomainId, setCreationDomainId] = useState("");
  const [sourceIds, setSourceIds] = useState<string[]>([]);
  const [insightDomainId, setInsightDomainId] = useState<string>();
  const creationDomain = domains.find(domain => domain.id === creationDomainId);
  const [entry, setEntry] = useState<StudioEntry>("personal");
  const [sessions, setSessions] = useState<StudioSession[]>([]);
  const [currentId, setCurrentId] = useState("");
  const [saved] = useState<StudioDocument[]>([]);
  const [selected, setSelected] = useState<StudioDocument | null>(null);
  const [examplesVisible, setExamplesVisible] = useState(false);
  const [selection, setSelection] = useState<string[]>([]);
  const [readerReturn, setReaderReturn] = useState<"home" | "studio" | "manage" | "domains">("manage");
  const [fileReturn,setFileReturn] = useState<"home"|"manage">("manage");
  const [fileRequest, setFileRequest] = useState<{ key: number; path?: string }>();
  const [prefill, setPrefill] = useState<{text:string;nonce:number}>();
  const [libraryRefreshKey, setLibraryRefreshKey] = useState(0);
  const intentDraft = useRef<ComposerDraft>({text:"", attachments:[]});
  const realSaving = useRef<Set<string>>(new Set());
  const extracting = useRef<Set<string>>(new Set());
  const serial = useRef(0);
  const domainsLoaded = useRef(false);

  useEffect(() => {
    if (!active || domainsLoaded.current) return;
    if (view !== "domains" && view !== "create-input" && view !== "insights") return;
    let live = true;
    void listPersistedDomains()
      .then((result) => {
        if (!live) return;
        domainsLoaded.current = true;
        if (result.ok && Array.isArray(result.domains)) {
          setDomains(result.domains);
        }
      })
      .catch(() => {
        // Keep graceful local fallback when backend is unavailable.
      });
    return () => { live = false; };
  }, [active, view]);
  const examples = useMemo(() => getStudioExamples(i18n.language).map(doc=>({...doc,example:true})), [i18n.language]);
  const current = sessions.find(session => session.id === currentId);
  const documents = useMemo(() => {
    const all = [...(journey?.ready ? journey.state.documents : []), ...saved, ...sessions.filter(session => !session.document.realSave).map(session => session.document), ...(examplesVisible ? examples : [])];
    return all.filter((doc, index) => (examplesVisible || !doc.example) && all.findIndex(other => other.id === doc.id && other.version === doc.version) === index);
  }, [saved, sessions, examplesVisible, examples, journey?.ready, journey?.state.documents]);

  useEffect(() => {
    if (active && journey?.ready && !journey.storageError && (journey.state.status === "new" || journey.state.status === "progress")) setJourneyOpen(true);
  }, [active, journey?.ready, journey?.state.status, journey?.storageError]);

  // Match the parent shell's size rules to the newly mounted view before paint.
  useLayoutEffect(() => { onViewChange?.(showJourney ? "journey" : view === "files" || view === "personal-save" ? "manage" : view === "create-input" ? "create" : view); }, [view, showJourney, onViewChange]);
  useEffect(() => {
    if (!assetRequest?.key) return;
    setJourneyOpen(false);
    if (journey?.ready && journey.state.status !== "complete" && journey.state.status !== "deferred") journey.update(previous=>({...previous,status:"deferred"}));
    if (assetRequest.documentId) {
      const document = journey?.state.documents.find(doc=>doc.id === assetRequest.documentId);
      if (journey?.ready && document) { setSelected(cloneDocument(document)); setReaderReturn("home"); setView("detail"); }
    }
    else if (assetRequest.path) { setFileReturn("manage"); setFileRequest(assetRequest); setView("files"); }
    else { if (assetRequest.view === "insights") setInsightDomainId(undefined); setView(assetRequest.view || "home"); }
  }, [assetRequest, journey?.ready]);
  useEffect(() => { if (openLibraryKey) {setJourneyOpen(false);setView("manage");if(journey?.ready && journey.state.status !== "complete")journey.update(previous=>({...previous,status:"deferred"}));} }, [openLibraryKey]);

  const startEntry = (next: StudioEntry) => {
    setEntry(next); setView("create-input");
  };
  const openExample = () => {
    const id = "example-personal";
    if (!sessions.some(session => session.id === id)) {
      const example = cloneDocument(examples[0]);
      example.summary = t("kdnaStudio.initialSummary");
      example.issues = example.issues.map(issue=>issue.id === "opening" ? {...issue,judgment:t("kdnaStudio.revisedUncertain"),why:t("kdnaStudio.initialWhy"),conditions:t("kdnaStudio.initialConditions"),source:t("kdnaStudio.initialSource")} : issue);
      setSessions(items => [...items, {id, entry:"personal", intent:t("kdnaStudio.sampleIntent"), example:true,
        document:{...example, stage:"draft"}, materials:[], notes:[]}]);
    }
    setExamplesVisible(true); setCurrentId(id); setView("studio");
  };

  const extractMaterial = async (id: string, title: string, content: string) => {
    if (extracting.current.has(id)) return;
    extracting.current.add(id);
    const initial: StudioMaterialReview = { title, status:"loading", candidates:[], rejected:[] };
    const update = (materialReview: StudioMaterialReview) =>
      setSessions(items => items.map(item => item.id === id ? {...item, materialReview} : item));
    update(initial);
    try {
      const result = await kdnaCreateExtract(t("kdnaStudio.materialExtractIntent"), [{ source:"paste", title, content }]);
      if (result.ok && result.candidates?.length && /^sha256:[0-9a-f]{64}$/.test(result.source_digest ?? "")) {
        update({...initial, status:"ready", candidates:result.candidates, digest:result.source_digest});
      } else {
        update({...initial, status:"error", error:result.error});
      }
    } catch {
      update({...initial, status:"error"});
    } finally {
      extracting.current.delete(id);
    }
  };

  const begin = (text: string, attachments: Attachment[] = []) => {
    const id = `draft-${++serial.current}`;
    const content = text.trim();
    const materials = [...attachments.map(item=>item.name), ...(creationDomain?.sources.filter(source=>sourceIds.includes(source.id)).map(source=>`${source.name} · ${source.location}`) || [])];
    const canExtract = entry === "materials" && !!content && !materials.length;
    const materialTitle = t("kdnaStudio.pastedMaterialLabel");
    const title = canExtract ? t("kdnaStudio.materialDraftTitle") : content.split(/\n/)[0].slice(0, 60) || t("kdnaStudio.untitled");
    const doc: StudioDocument = {id, title, summary:canExtract ? "" : content, domain:creationDomain?.name || t("kdnaSpace.domains.unclassified"), relation:"mine", stage:"draft", version:"0.1",
      updated:t("kdnaStudio.savedWindow"), author:t("kdnaStudio.savedWindow"), source:t("kdnaStudio.manualSource"), issues:[], changes:[]};
    setSessions(items => [...items, {id, entry, intent:content, example:false, document:doc, materials, notes:[]}]);
    if (canExtract) void extractMaterial(id, materialTitle, content);
    if (creationDomain) {
      const nextDocumentIds = [...new Set([...creationDomain.documentIds, id])];
      setDomains(items=>items.map(domain=>domain.id===creationDomain.id ? {...domain,documentIds:nextDocumentIds} : domain));
      void updatePersistedDomain(creationDomain.id, { documentIds: nextDocumentIds }).catch(() => {});
    }
    intentDraft.current={...intentDraft.current,text:"",attachments:[]};
    setCurrentId(id); setView("studio"); return true;
  };
  const openDocument = (doc: StudioDocument, from: "home" | "studio" | "manage" | "domains" = "manage") => {
    setSelected(cloneDocument(doc)); setReaderReturn(from); setView("detail");
  };
  const nextDraftVersion = (doc:StudioDocument) => {
    const versions=documents.filter(item=>item.id===doc.id).map(item=>item.version);
    const parsedMajor=Number.parseInt(doc.version);
    const major=Number.isFinite(parsedMajor) ? parsedMajor : 1;
    let minor=(Number.parseInt(doc.version.split(".")[1]) || 0)+1;
    while(versions.includes(`${major}.${minor}`)) minor++;
    return `${major}.${minor}`;
  };
  const revise = (doc: StudioDocument) => {
    const id = `revision-${++serial.current}`;
    const derived = doc.relation === "collected";
    const next:StudioDocument = {...cloneDocument(doc), stage:"draft", version:derived ? "0.1" : nextDraftVersion(doc), changes:[t("kdnaStudio.reviseChange")]};
    if (derived) Object.assign(next,{id:`${doc.id}-derived-${serial.current}`,relation:"mine",author:t("kdnaStudio.currentCreation"),source:`${t("kdnaStudio.derivedFrom")} ${doc.title} · ${doc.version}\n${doc.author}\n${doc.source}`});
    setSessions(items => [...items, {id, entry:"personal", intent:doc.title, example:doc.example===true, document:next, materials:[], notes:[]}]);
    setCurrentId(id); setView("studio");
  };
  const openLibraryDocument = (doc:StudioDocument) => {
    const ongoing=sessions.find(session=>session.document.id===doc.id && session.document.version===doc.version);
    if(doc.stage === "draft" && ongoing) {setCurrentId(ongoing.id);setView("studio");}
    else openDocument(doc);
  };
  const updateSession = (next: StudioSession) => {
    const previous=sessions.find(item=>item.id===next.id);
    // Saving freezes a content snapshot; the first subsequent content edit starts a distinct draft.
    const contentChanged=previous && JSON.stringify(previous.document)!==JSON.stringify(next.document);
    const updated=previous?.document.stage === "saved" && contentChanged ? {...next,document:{...next.document,stage:"draft" as const,version:nextDraftVersion(previous.document)}} : next;
    setSessions(items=>items.map(item=>item.id===updated.id?updated:item));
  };
  const saveRealDocument = async (sessionId:string, doc:StudioDocument): Promise<RealSaveResult> => {
    const session = sessions.find(item => item.id === sessionId);
    if (!session) return {ok:false, code:"KDNA_WORK_SESSION_MISSING", error:"draft session not found"};
    if (session.document.realSave) return {ok:false, code:"KDNA_WORK_REVISION_REQUIRED", error:"this draft already has a real version"};
    if (session.materials.length > 0) return {ok:false, code:"KDNA_WORK_ATTACHMENTS_UNSUPPORTED", error:"materials are not supported by the current native create"};
    if (realSaving.current.has(sessionId)) return {ok:false, code:"KDNA_WORK_SAVE_IN_PROGRESS", error:"a save is already in progress"};
    realSaving.current.add(sessionId);
    try {
      const assetId = session.document.assetId || newWorkAssetId();
      const withId = ensureWorkAssetId({...doc, assetId});
      if (!session.document.assetId) {
        setSessions(items => items.map(item => item.id === sessionId ? {...item, document:{...item.document, assetId}} : item));
      }
      let existing;
      try {
        existing = await libraryAssets();
      } catch (exc) {
        return {ok:false, code:"KDNA_WORK_BACKEND_UNAVAILABLE", error: exc instanceof Error ? exc.message : String(exc)};
      }
      if (!existing.ok) return {ok:false, code:"KDNA_WORK_BACKEND_UNAVAILABLE", error:"the library index is unreadable"};
      if (findExistingAsset(existing.assets, assetId)) {
        return {ok:false, code:"KDNA_WORK_REVISION_REQUIRED", error:`${assetId} already exists in the real library`};
      }
      let response: LibraryAuthorCreateResult;
      const materialSource = session.materialReview && withId.issues.some(issue => issue.material_source_digest)
        ? {title:session.materialReview.title, content:session.intent} : undefined;
      try {
        response = await libraryAuthorCreate({
          draft: materialSource ? {...withId, material_source:materialSource} : withId,
          language: i18n.language || "en",
          asset_id: assetId,
          choice: session.skipped ? "uncertain" : (session.confirmedChoice || session.choice),
        });
      } catch (exc) {
        return {ok:false, code:"KDNA_WORK_BACKEND_UNAVAILABLE", error: exc instanceof Error ? exc.message : String(exc)};
      }
      if (!response.ok) return mapAuthorCreateFailure(response);
      const success = mapAuthorCreateSuccess(response);
      if (!success.ok || !success.entry) return success;
      const receipt = receiptFromResult(success, withId.title);
      if (!receipt) return {ok:false, code:"KDNA_WORK_ENTRY_MISSING", error:"the save receipt could not be formed"};
      const savedDoc: StudioDocument = {...cloneDocument(withId), version: success.version || withId.version, stage:"saved", assetId, realSave: receipt};
      setSessions(items => items.map(item => item.id === sessionId ? {...item, document:savedDoc} : item));
      setLibraryRefreshKey(key => key + 1);
      return success;
    } finally {
      realSaving.current.delete(sessionId);
    }
  };
  const reviseRealDocument = async (sessionId:string, doc:StudioRevisionDocument, note:string): Promise<RealSaveResult> => {
    const session = sessions.find(item => item.id === sessionId);
    if (!session) return {ok:false, code:"KDNA_WORK_SESSION_MISSING", error:"draft session not found"};
    const receipt = session.document.realSave;
    if (!receipt) return {ok:false, code:"KDNA_WORK_REVISION_BASE_MISSING", error:"this draft has no real version to revise"};
    if (session.materials.length > 0) return {ok:false, code:"KDNA_WORK_ATTACHMENTS_UNSUPPORTED", error:"materials are not supported by the current native create"};
    if (realSaving.current.has(sessionId)) return {ok:false, code:"KDNA_WORK_SAVE_IN_PROGRESS", error:"a save is already in progress"};
    realSaving.current.add(sessionId);
    try {
      let response: LibraryAuthorReviseResult;
      const savedLimitIds = new Set(session.document.issues.filter(issue => issue.replacement_limit).map(issue => issue.id));
      const editedLimitIds = new Set(doc.replacement_limit_edits);
      const requestIssues = doc.issues.map(issue => {
        if (!savedLimitIds.has(issue.id) || editedLimitIds.has(issue.id)) return issue;
        const { replacement_limit: _savedLimit, ...rest } = issue;
        return rest;
      });
      try {
        response = await libraryAuthorRevise({
          draft: {...doc, issues: requestIssues},
          asset_id: receipt.asset_id,
          base_version: receipt.version,
          language: i18n.language || "en",
          choice: session.skipped ? "uncertain" : (session.confirmedChoice || session.choice),
          note,
        });
      } catch (exc) {
        return {ok:false, code:"KDNA_WORK_BACKEND_UNAVAILABLE", error: exc instanceof Error ? exc.message : String(exc)};
      }
      if (!response.ok) return mapRevisionFailure(response);
      const success = mapRevisionSuccess(response);
      if (!success.ok || !success.entry) return success;
      const newReceipt = receiptFromResult(success, doc.title);
      if (!newReceipt) return {ok:false, code:"KDNA_WORK_ENTRY_MISSING", error:"the revision receipt could not be formed"};
      const { withdrawn_judgment_ids = [], replacement_limit_edits: _limitEdits, ...revisedDocument } = doc;
      const activeIssues = revisedDocument.issues.filter(issue => !withdrawn_judgment_ids.includes(issue.id));
      const savedDoc: StudioDocument = {...cloneDocument({...revisedDocument, issues: activeIssues}), version: success.version || doc.version, stage:"saved", assetId: receipt.asset_id, realSave: newReceipt};
      setSessions(items => items.map(item => item.id === sessionId ? {...item, document:savedDoc} : item));
      setLibraryRefreshKey(key => key + 1);
      return success;
    } finally {
      realSaving.current.delete(sessionId);
    }
  };

  const draftInsight = (insight: KdnaInsightDraft) => {
    // Fiction can only seed a new example or revise an owned example. Recheck at the mutation boundary.
    if (!insight.example) return;
    const target = insight.targetDocumentId ? documents.filter(doc=>doc.id === insight.targetDocumentId && doc.example && doc.relation === "mine").sort((a,b)=>b.version.localeCompare(a.version,undefined,{numeric:true}))[0] : undefined;
    if (insight.targetDocumentId && !target) return;
    const id = `insight-draft-${++serial.current}`;
    const domain = domains.find(item=>item.id===insight.domainId);
    const issue = {id:`insight-${serial.current}`,question:insight.question,judgment:insight.judgment,why:insight.why,conditions:insight.conditions,source:insight.source};
    const document:StudioDocument = target ? {...cloneDocument(target),stage:"draft",version:nextDraftVersion(target),issues:[...target.issues,issue],changes:[t("kdnaStudio.insightChange")]} : {
      id,title:insight.title,summary:insight.question,domain:domain?.name || t("kdnaSpace.domains.unclassified"),relation:"mine",stage:"draft",version:"0.1",example:true,
      updated:t("kdnaStudio.savedWindow"),author:t("kdnaStudio.example"),source:insight.source,issues:[issue],changes:[t("kdnaStudio.insightChange")],
    };
    setSessions(items=>[...items,{id,entry:"personal",intent:insight.question,example:true,document,materials:[],notes:[]}]);
    if (domain) {
      const nextDocumentIds = [...new Set([...domain.documentIds, document.id])];
      setDomains(items=>items.map(item=>item.id===domain.id ? {...item,documentIds:nextDocumentIds} : item));
      void updatePersistedDomain(domain.id, { documentIds: nextDocumentIds }).catch(() => {});
    }
    setExamplesVisible(true); setCurrentId(id); setView("studio");
  };
  const [readerTabs, setReaderTabs] = useState<ReaderTabItem[]>([]);
  const readerTabsRef = useRef<ReaderTabItem[]>(readerTabs);
  readerTabsRef.current = readerTabs;
  useEffect(() => {
    return () => {
      for (const tab of readerTabsRef.current) {
        if (tab.descriptor.kind === "selection") {
          void Promise.resolve(releaseKdnaSelection(tab.descriptor.selectionId)).catch(() => {});
        }
      }
    };
  }, []);
  const [activeReaderTabId, setActiveReaderTabId] = useState<string | null>(null);
  const [recentShelf, setRecentShelf] = useState<RecentShelfItem[]>(() => readRecentShelf());
  const readerTabSerial = useRef(0);
  const [libraryTab, setLibraryTab] = useState<"real" | "preview">("real");
  const [personalDraft, setPersonalDraft] = useState<PersonalDraft | null>(null);
  const [personalStateKey, setPersonalStateKey] = useState(0);
  const [personalLinkError, setPersonalLinkError] = useState("");
  const back = () => setView(view === "detail" ? readerReturn : view === "create-input" ? "create" : view === "real-detail" ? "manage" : view === "personal-save" ? (personalDraft?.returnView || "manage") : "home");

  const openDescriptorsInReader = (descriptors: ReaderSourceDescriptor[]) => {
    if (!descriptors.length) return;
    setJourneyOpen(false);
    if (journey?.ready && journey.state.status !== "complete" && journey.state.status !== "deferred") {
      journey.update((previous) => ({ ...previous, status: "deferred" }));
    }
    const neutralTitle = t("kdnaPersonal.neutralTitle");
    const next = [...readerTabsRef.current];
    let targetActiveId: string | null = null;
    const shelfEntries: Array<Omit<RecentShelfItem, "openedAt">> = [];
    for (const descriptor of descriptors) {
      const key = descriptorTabKey(descriptor);
      const existing = next.find((item) => item.tabKey === key);
      if (existing) {
        targetActiveId = existing.tabId;
        continue;
      }
      const tabId = `reader-tab-${++readerTabSerial.current}`;
      const title = descriptorInitialTitle(descriptor, neutralTitle);
      const fileName = descriptorFileName(descriptor);
      const isVault = descriptor.kind === "library-protected";
      const isLib = descriptor.kind === "library-public" || isVault;
      const tab: ReaderTabItem = {
        tabId,
        tabKey: key,
        title,
        fileName,
        version: isLib ? descriptor.entry.version : undefined,
        assetId: isLib ? descriptor.entry.asset_id : undefined,
        sha256: isLib
          ? (descriptor.entry.asset_sha256 || descriptor.entry.sha256)
          : descriptor.sha256,
        protected: isVault,
        descriptor,
        activeEntry: "asset",
        activePage: "view",
        activeJudgmentId: null,
        scrollY: 0,
        issueQuery: "",
        unlocked: !isVault,
        openedAt: Date.now(),
      };
      next.push(tab);
      targetActiveId = tabId;
      shelfEntries.push({
        key,
        kind: isVault ? "library-protected" : isLib ? "library-public" : "local",
        title,
        fileName,
        assetId: tab.assetId,
        version: tab.version,
        sha256: tab.sha256,
        protected: tab.protected,
      });
    }
    readerTabsRef.current = next;
    setReaderTabs(next);
    if (targetActiveId) setActiveReaderTabId(targetActiveId);
    if (shelfEntries.length) {
      let latestShelf = recentShelf;
      for (const shelfEntry of shelfEntries) {
        latestShelf = recordRecentShelf(shelfEntry);
      }
      setRecentShelf(latestShelf);
    }
    setView("real-detail");
  };

  const openLibraryEntryInReader = (entry: LibraryAssetEntry) => {
    const descriptor: ReaderSourceDescriptor = protectedEntry(entry)
      ? { kind: "library-protected", entry }
      : { kind: "library-public", entry };
    openDescriptorsInReader([descriptor]);
  };

  const updateReaderTab = (tabId: string, patch: Partial<ReaderTabItem>) => {
    const prev = readerTabsRef.current;
    const idx = prev.findIndex((item) => item.tabId === tabId);
    if (idx < 0) return;
    const cur = prev[idx];
    const changed = (Object.keys(patch) as Array<keyof ReaderTabItem>).some(
      (key) => cur[key] !== patch[key],
    );
    if (!changed) return;
    const updated = { ...cur, ...patch };
    const next = [...prev];
    next[idx] = updated;
    readerTabsRef.current = next;
    setReaderTabs(next);
    if (patch.title || patch.version || patch.assetId || patch.sha256) {
      setRecentShelf(
        recordRecentShelf({
          key: updated.tabKey,
          kind:
            updated.descriptor.kind === "library-protected"
              ? "library-protected"
              : updated.descriptor.kind === "library-public"
                ? "library-public"
                : "local",
          title: updated.title,
          fileName: updated.fileName,
          assetId: updated.assetId,
          version: updated.version,
          sha256: updated.sha256,
          protected: updated.protected,
        }),
      );
    }
  };

  const closeReaderTab = (tabId: string) => {
    const prev = readerTabsRef.current;
    const idx = prev.findIndex((item) => item.tabId === tabId);
    if (idx < 0) return;
    const next = prev.filter((item) => item.tabId !== tabId);
    readerTabsRef.current = next;
    setReaderTabs(next);
    if (activeReaderTabId === tabId) {
      const neighbor = next[Math.min(idx, next.length - 1)] ?? null;
      setActiveReaderTabId(neighbor?.tabId ?? null);
    }
  };

  const openShelfItemInReader = (item: RecentShelfItem) => {
    if ((item.kind === "library-public" || item.kind === "library-protected") && item.assetId && item.version) {
      void libraryAssets()
        .then((res) => {
          const matched = res.assets?.find(
            (entry) => entry.asset_id === item.assetId && entry.version === item.version,
          );
          if (matched) openLibraryEntryInReader(matched);
        })
        .catch(() => {});
    }
  };

  const buildStudioDocFromReader = (ctx: ReaderRevisionContext): StudioDocument => {
    const judgments = ctx.whole?.judgments?.length
      ? ctx.whole.judgments
      : ctx.currentJudgment
        ? [ctx.currentJudgment]
        : [];
    const issues = judgments.length
      ? judgments.map((j) => ({
          id: j.id,
          question: j.question || j.id,
          judgment: j.statement || "",
          why: j.reasons?.map((r) => r.statement).filter(Boolean).join("\n") || "",
          conditions: j.boundaries?.statements?.join("\n") || "",
          source: ctx.asset.title || ctx.asset.id,
        }))
      : ctx.asset.catalog.map((row) => ({
          id: row.id,
          question: row.question || row.id,
          judgment: "",
          why: "",
          conditions: "",
          source: ctx.asset.title || ctx.asset.id,
        }));
    const nextVersion = nextPersonalVersion(ctx.libraryEntry?.version || ctx.asset.version || "1.0.0");
    return {
      id: `reader-rev-${++serial.current}`,
      assetId: ctx.libraryEntry?.asset_id || ctx.asset.id,
      title: ctx.asset.title || ctx.libraryEntry?.title || t("kdnaStudio.untitled"),
      summary: ctx.asset.summary || ctx.libraryEntry?.summary || "",
      domain: ctx.libraryEntry?.domain || t("kdnaSpace.domains.unclassified"),
      relation: "mine",
      stage: "draft",
      version: nextVersion,
      updated: t("kdnaStudio.savedWindow"),
      author: t("kdnaStudio.currentCreation"),
      source: `${t("kdnaStudio.derivedFrom")} ${ctx.asset.title || ctx.asset.id} · ${ctx.asset.version || ""}`,
      issues,
      changes: [t("kdnaStudio.reviseChange")],
      ...(ctx.libraryEntry && !protectedEntry(ctx.libraryEntry)
        ? {
            realSave: {
              asset_id: ctx.libraryEntry.asset_id,
              version: ctx.libraryEntry.version,
              title: ctx.libraryEntry.title || ctx.asset.title || ctx.libraryEntry.asset_id,
              file: ctx.libraryEntry.file || "",
              sha256: ctx.libraryEntry.asset_sha256 || ctx.libraryEntry.sha256 || "",
              saved_at: ctx.libraryEntry.added_at || new Date().toISOString(),
            },
          }
        : {}),
    };
  };

  const reviseFromReader = (ctx: ReaderRevisionContext) => {
    if (ctx.libraryEntry && protectedEntry(ctx.libraryEntry)) {
      const existingSource = sourceForPersonalEntry(ctx.libraryEntry);
      if (existingSource) {
        openPersonalSave(
          existingSource.document,
          existingSource.origin,
          existingSource.sessionId,
          existingSource.existing,
          existingSource.existingEntry,
        );
        return;
      }
      const doc = buildStudioDocFromReader(ctx);
      openPersonalSave(doc, "studio", undefined, undefined, ctx.libraryEntry);
      return;
    }
    const doc = buildStudioDocFromReader(ctx);
    const id = `revision-${++serial.current}`;
    setSessions((items) => [
      ...items,
      { id, entry: "personal", intent: doc.title, example: false, document: doc, materials: [], notes: [] },
    ]);
    setCurrentId(id);
    setView("studio");
  };

  const savePublicToVaultFromReader = (ctx: ReaderRevisionContext) => {
    const doc = buildStudioDocFromReader(ctx);
    openPersonalSave(doc, "studio");
  };

  // Handle cold/hot double-click & window drag-drop `.kdna` handover directly into reader tabs.
  useEffect(() => {
    if (!externalOpenRequest?.key || !externalOpenRequest.files.length) return;
    openDescriptorsInReader(externalOpenRequest.files);
    onExternalOpenHandled?.(externalOpenRequest.key);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [externalOpenRequest?.key]);

  const openPersonalSave = (document: StudioDocument, origin: "journey" | "studio", sessionId?: string, existing?: PersonalSaveReceipt, existingEntry?: LibraryAssetEntry) => {
    setPersonalLinkError("");
    setPersonalDraft({
      document: cloneDocument(document),
      origin,
      sessionId,
      existing: existing || document.personalSave,
      existingEntry,
      returnView: view,
      returnJourney: showJourney,
    });
    if (showJourney) setJourneyOpen(false);
    setView("personal-save");
  };

  const closePersonalSave = () => {
    const target = personalDraft;
    setPersonalDraft(null);
    setView(target?.returnView || "manage");
    if (target?.returnJourney && journey?.ready) setJourneyOpen(true);
  };

  const personalSaved = (receipt: PersonalSaveReceipt, _entry?: LibraryAssetEntry) => {
    setPersonalLinkError("");
    if (personalDraft?.origin === "journey") {
      if (journey?.ready) {
        const documentId = personalDraft.document.id;
        const linked = journey.update(previous => ({
          ...previous,
          documents: previous.documents.map(document =>
            document.id === documentId ? { ...document, personalSave: receipt } : document,
          ),
        }));
        if (!linked) setPersonalLinkError(t("kdnaPersonal.linkSaveFailed"));
      }
    } else if (personalDraft?.sessionId) {
      const sessionId = personalDraft.sessionId;
      setSessions(items => items.map(item =>
        item.id === sessionId
          ? { ...item, document: { ...item.document, personalSave: receipt } }
          : item,
      ));
    }
    setPersonalStateKey(key => key + 1);
    setLibraryRefreshKey(key => key + 1);
  };

  const openPersonalReader = (entry: LibraryAssetEntry) => {
    setPersonalDraft(null);
    openLibraryEntryInReader(entry);
  };

  const sourceForPersonalEntry = (entry: LibraryAssetEntry): PersonalDraft | null => {
    const journeyDocument = journey?.ready
      ? journey.state.documents.find(document =>
          document.personalSave?.asset_id === entry.asset_id
          && document.personalSave.version === entry.version)
      : undefined;
    if (journeyDocument) {
      return {
        document: journeyDocument,
        origin: "journey",
        existing: journeyDocument.personalSave,
        existingEntry: entry,
        returnView: "real-detail",
        returnJourney: false,
      };
    }
    const session = sessions.find(item =>
      item.document.personalSave?.asset_id === entry.asset_id
      && item.document.personalSave.version === entry.version);
    if (session) {
      return {
        document: session.document,
        origin: "studio",
        sessionId: session.id,
        existing: session.document.personalSave,
        existingEntry: entry,
        returnView: "real-detail",
        returnJourney: false,
      };
    }
    return null;
  };

  return <div className="kdna-space kdna-studio-space" data-testid="kdna-space">
    <div hidden={showJourney} className="kdna-workspace-content">
    {journey?.storageError === "save" && !journeyOpen && <p role="status" className="kdna-journey-storage-notice">{journeyUi.saveError}</p>}
    {personalLinkError && <p role="status" className="kdna-personal-error" data-testid="kdna-personal-link-error">{personalLinkError}</p>}
    {contentActive && view === "personal-save" && <PageBack label={t("kdnaPersonal.cancel")} onClick={closePersonalSave} testId="kdna-personal-back" />}
    {contentActive && view === "real-detail" && (
      <>
        <PageBack label={t("kdnaReader.backToLibrary")} onClick={() => setView("manage")} testId="kdna-real-back" />
        <PageTitle>
          {(readerTabs.find((tab) => tab.tabId === activeReaderTabId) ?? readerTabs[readerTabs.length - 1])?.title || t("kdnaStudio.library")}
        </PageTitle>
      </>
    )}
    {contentActive && view !== "home" && view !== "files" && view !== "domains" && view !== "insights" && view !== "real-detail" && view !== "personal-save" && <>
      <PageBack label={t(view === "detail" ? readerReturn === "studio" ? "kdnaStudio.backCreation" : readerReturn === "home" ? "kdnaStudio.backHome" : readerReturn === "domains" ? "kdnaStudio.backDomains" : "kdnaStudio.backLibrary" : view === "create-input" ? "kdnaStudio.backCreateHome" : "kdnaStudio.backHome")} onClick={back} testId={view === "create-input" ? "kdna-back-creation-home" : undefined}/>
      <PageTitle>{view === "manage" ? t("kdnaStudio.library") : view === "detail" ? selected?.title : view === "studio" ? current?.document.title : view === "create-input" ? t(`kdnaStudio.starts.${entry}.title`) : t("kdnaStudio.creationTitle")}</PageTitle>
    </>}

    <div hidden={view !== "home"} data-testid="kdna-empty"><KdnaWelcomeHome onLibrary={()=>setView("manage")} onCreate={()=>setView("create")}
      journeyNote={journey?.storageError === "read" ? journeyUi.readError : undefined}
      onExplore={journey?.ready && journey.state.status !== "complete" && journey.storageError !== "read" ? ()=>setJourneyOpen(true) : undefined}/></div>
    {view === "create" && <section className={`kdna-studio-home is-entry kdna-page-home${sessions.length ? " has-drafts" : ""}`} data-testid="kdna-creation">
      {sessions.length > 0 && <div className="kdna-studio-resume"><div><h2>{t("kdnaStudio.continue")}</h2><span>{t("kdnaStudio.savedWindow")}</span></div>
        {sessions.slice(-3).reverse().map(session => <button type="button" key={session.id} onClick={() => {setCurrentId(session.id);setView("studio");}} data-testid="kdna-resume">
          <span className="kdna-studio-resume-icon"><Icon name="pencil" size={18}/></span><span><strong>{session.document.title}</strong><small>{session.document.realSave ? t("kdnaStudio.realSavedState") : session.example ? t("kdnaStudio.example") : t(session.document.stage === "saved" ? "kdnaStudio.savedState" : "kdnaStudio.notStarted")} · {t("kdnaStudio.topics")} {session.document.issues.length}</small></span><Icon name="chevronRight" size={17}/>
        </button>)}
      </div>}
      <div className="kdna-page-intro kdna-page-intro--center">
        {!sessions.length && <LineIllustration name={entry === "materials" ? "material-distillation" : "judgment-co-create"} className="kdna-page-intro-illustration"/>}
        <h2 className="kdna-page-intro-title">{t("kdnaStudio.homeTitle")}</h2>
        <p className="kdna-page-intro-description">{t("kdnaStudio.homeIntro")}</p>
        <div className="kdna-studio-starts" aria-label={t("kdnaStudio.beginWith")}>
          {STARTS.map(start => <button type="button" key={start.id} onClick={() => startEntry(start.id)} data-testid={`kdna-start-${start.id}`}>
            <Icon name={start.icon} size={19}/><strong>{t(`kdnaStudio.starts.${start.id}.title`)}</strong><span>{t(`kdnaStudio.starts.${start.id}.hint`)}</span>
          </button>)}
        </div>
        <div className="kdna-studio-home-links">
          <button type="button" onClick={openExample} data-testid="kdna-example-start"><Icon name="play" size={14}/>{t("kdnaStudio.sample")}<Icon name="chevronRight" size={13}/></button>
          <span aria-hidden="true"/>
          <button type="button" onClick={() => setView("manage")} data-testid="kdna-browse"><Icon name="book" size={15}/>{t("kdnaStudio.browse")}</button>
        </div>
      </div>
    </section>}

    {view === "create-input" && <section className="kdna-studio-entry-input" data-testid="kdna-creation-input">
      <p className="kdna-studio-entry-input-intro">{t(`kdnaStudio.starts.${entry}.description`)}</p>
      <div className="kdna-studio-home-composer" data-testid="kdna-intent-composer">
        {contentActive && <Composer minimal mode="discuss" modeReady configurationDisabled model="" connected running={false}
          retainedDraft={intentDraft} draftIdentity="kdna-creation-intent" dictationOwner="kdna-creation-intent"
          placeholder={t("kdnaStudio.placeholder",{example:t(`kdnaStudio.starts.${entry}.prompt`)})} prefill={prefill} onPrefillConsumed={() => setPrefill(undefined)}
          onSend={begin} onInterrupt={()=>{}} onModeChange={()=>{}} onModelChange={()=>{}} />}
      </div>
      <p className="kdna-studio-entry-boundary">{t(entry === "materials" ? "kdnaStudio.materialInputBoundary" : "kdnaStudio.inputBoundary")}</p>
      {domains.length > 0 && <div className="kdna-creation-domain">
        <label><span>{t("kdnaStudio.domainChoice")}</span><select value={creationDomain?.id || ""} onChange={event=>{setCreationDomainId(event.target.value);setSourceIds([]);}} data-testid="kdna-creation-domain">
          <option value="">{t("kdnaStudio.noDomain")}</option>{domains.map(domain=><option key={domain.id} value={domain.id}>{domain.name}</option>)}
        </select></label>
        {creationDomain?.focus && <p className="kdna-creation-focus"><strong>{t("kdnaStudio.domainFocus")}</strong>{creationDomain.focus}</p>}
        {creationDomain?.sources.length ? <details><summary>{t("kdnaStudio.domainSources")} · {creationDomain.sources.length}</summary><p>{t("kdnaStudio.sourcePreview")}</p>{creationDomain.sources.map(source=><label key={source.id}><input type="checkbox" checked={sourceIds.includes(source.id)} onChange={event=>setSourceIds(items=>event.target.checked ? [...items,source.id] : items.filter(id=>id!==source.id))}/><span>{source.name}<small>{source.location}</small></span></label>)}</details> : null}
      </div>}
    </section>}

    {sessions.map(session => <div key={session.id} className="kdna-studio-retained" hidden={view !== "studio" || currentId !== session.id}>
      <KdnaStudio active={contentActive && view === "studio" && currentId === session.id} session={session} versions={[...(journey?.ready ? journey.state.documents : []),...saved,...examples.filter(doc=>doc.stage === "saved"),...sessions.filter(item=>item.id!==session.id).map(item=>item.document)].filter(doc=>!doc.realSave && doc.id===session.document.id)}
        onRetryMaterial={title => void extractMaterial(session.id, title, session.intent)}
        onChange={updateSession} onExample={openExample} onSave={doc=>saveRealDocument(session.id,doc)} onRevise={(doc,note)=>reviseRealDocument(session.id,doc,note)} onSavePersonal={doc=>openPersonalSave(doc,"studio",session.id)} onReadReal={entry=>{setLibraryTab("real");openLibraryEntryInReader(entry);}}/>
    </div>)}

    <div hidden={view !== "domains"}><KdnaDomainsView active={contentActive && view === "domains"} domains={domains} documents={documents} persisted onChange={setDomains} onBack={()=>setView("home")}
      onCreate={domain=>{setCreationDomainId(domain.id);setSourceIds([]);if(domain.focus.trim()){if(!intentDraft.current.text.trim()){setEntry("research");setPrefill({text:domain.focus,nonce:++serial.current});}setView("create-input");}else setView("create");}} onOpenDocument={doc=>openDocument(doc,"domains")}
      onOpenInsights={domainId=>{setInsightDomainId(domainId);setView("insights");}}/></div>
    <div hidden={view !== "insights"}><KdnaInsightsView active={contentActive && view === "insights"} domains={domains} documents={documents} filterDomainId={insightDomainId}
      onBack={()=>setView("home")} onDraft={draftInsight} onManageDomains={()=>setView("domains")}/></div>
    <section hidden={view !== "manage"} data-testid="kdna-manager" className="kdna-studio-library">
      {libraryTab === "real" ? (
        <>
          <KdnaPersonalSection
            active={contentActive && view === "manage" && libraryTab === "real"}
            ownerId={ownerId}
            refreshKey={libraryRefreshKey}
            stateKey={personalStateKey}
            onOpen={openLibraryEntryInReader}
            onCreate={() => setView("create")}
            onChanged={() => { setLibraryRefreshKey(key => key + 1); setPersonalStateKey(key => key + 1); }}
          />
          <KdnaRealLibrarySection
            title={t("kdnaPersonal.otherRealAssets")}
            active={contentActive && view === "manage" && libraryTab === "real"}
            refreshKey={libraryRefreshKey}
            onOpen={openLibraryEntryInReader}
            onRerunTask={onRerunTask}
            openReaderTabCount={readerTabs.length}
            onReturnToReader={() => setView("real-detail")}
            onOpenLocalReader={() => setView("real-detail")}
          />
        </>
      ) : (
        <>
          <div className="kdna-real-preview-divider" data-testid="kdna-preview-divider" title={t("kdnaStudio.previewHint")}>{t("kdnaLibrary.real.previewDivider")}</div>
          <KdnaLibraryView controls={<>
<div className="kdna-studio-library-context"><span>{t("kdnaStudio.savedWindow")}</span><button type="button" data-testid="kdna-toggle-examples" onClick={()=>setExamplesVisible(value=>!value)}>{t(examplesVisible ? "kdnaStudio.hideExamples" : "kdnaStudio.examples")}</button></div>
          {examplesVisible && <p className="kdna-studio-example-note" data-testid="kdna-design-notice"><span className="kdna-studio-dot"/>{t("kdnaStudio.example")}</p>}
          </>} documents={documents} onOpen={openLibraryDocument} onCreate={()=>setView("create")} onOpenFiles={()=>{setFileReturn("manage");setFileRequest(undefined);setView("files");}}
            personalDocumentId={journey?.ready ? journey.state.documentId : undefined} personalHidden={journey?.state.sidebarHidden}
            onRestorePersonal={()=>{journey?.update(previous=>({...previous,sidebarHidden:false}),{preserveOnFailure:true});}}/>
        </>
      )}
      <details
        className="mt-4 pt-3 border-t border-line"
        data-testid="kdna-library-more-tools"
        open={libraryTab === "preview" ? true : undefined}
      >
        <summary
          className="cursor-pointer select-none text-caption font-medium text-muted hover:text-ink"
          data-testid="kdna-library-more-tools-summary"
        >
          {t("kdnaSpace.libraryMoreTools")}
        </summary>
        <div className="kdna-real-library-tabs mt-3" role="tablist" aria-label={t("kdnaLibrary.real.sectionTitle")}>
          <button type="button" role="tab" aria-selected={libraryTab === "real"} data-testid="kdna-library-tab-real" onClick={() => setLibraryTab("real")}>{t("kdnaLibrary.real.sectionTitle")}</button>
          <button type="button" role="tab" aria-selected={libraryTab === "preview"} data-testid="kdna-library-tab-preview" onClick={() => setLibraryTab("preview")}>{t("kdnaLibrary.real.tabPreview")}</button>
          {onOpenLegacyBrowse && (
            <button type="button" className="kdna-library-legacy-btn" data-testid="kdna-open-legacy-browse" onClick={onOpenLegacyBrowse}>
              {t("kdnaSpace.legacyBrowse")}
            </button>
          )}
        </div>
      </details>
    </section>
    {view === "detail" && selected && <section data-testid="kdna-detail"><KdnaReaderView document={selected} documents={documents} onRevise={revise} selection={selection} onSelectionChange={setSelection}/></section>}
    {view === "personal-save" && personalDraft && (
      <section data-testid="kdna-personal-save">
        <KdnaPersonalSavePanel
          draft={personalDraft.document}
          existing={personalDraft.existing}
          existingEntry={personalDraft.existingEntry}
          language={i18n.language}
          ownerId={ownerId}
          defaultLabel={personalDraft.origin === "journey" ? t("kdnaPersonal.defaultJourneyLabel") : ""}
          onClose={closePersonalSave}
          onSaved={personalSaved}
          onOpenReader={openPersonalReader}
          onStateChanged={() => setPersonalStateKey(key => key + 1)}
        />
      </section>
    )}
    {(view === "real-detail" || readerTabs.length > 0) && (
      <section data-testid="kdna-real-detail" hidden={view !== "real-detail"}>
        <KdnaReaderTabs
          tabs={readerTabs}
          activeTabId={activeReaderTabId}
          recentShelf={recentShelf}
          onSelectTab={setActiveReaderTabId}
          onCloseTab={closeReaderTab}
          onUpdateTab={updateReaderTab}
          onOpenExternalFiles={(files) => openDescriptorsInReader(files)}
          onOpenShelfItem={openShelfItemInReader}
          onRemoveShelfItem={(key) => setRecentShelf(removeRecentShelf(key))}
          onStartTaskWithJudgment={onStartTask}
          onReviseAsset={reviseFromReader}
          onSavePublicToVault={savePublicToVaultFromReader}
          onImportedToVault={(entry) => {
            setLibraryRefreshKey((key) => key + 1);
            setPersonalStateKey((key) => key + 1);
            openLibraryEntryInReader(entry);
          }}
          onRerunTask={onRerunTask}
        />
      </section>
    )}
    {view === "files" && <KdnaFileCollection active={contentActive} assetRequest={fileRequest} onAssetOpened={onAssetOpened} backLabel={t(fileReturn === "home" ? "kdnaStudio.backHome" : "kdnaStudio.backLibrary")} onExit={()=>setView(fileReturn)}/>}
    </div>
    {active && journeyOpen && journey?.ready && <KdnaJourney controller={journey} onClose={()=>setJourneyOpen(false)} onOpen={(document,edit)=>{setJourneyOpen(false);if(edit)revise(document);else openDocument(document,"home");}} onSavePersonal={(document)=>openPersonalSave(document,"journey")}/>}
  </div>;
}
