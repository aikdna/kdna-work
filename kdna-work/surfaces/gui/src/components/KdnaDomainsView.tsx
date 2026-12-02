import { useEffect, useLayoutEffect, useId, useMemo, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { getDomainUi, type DomainUi } from "../locales/kdnaDomainsUi";
import {
  createPersistedDomain,
  deletePersistedDomain,
  listPersistedDomains,
  updatePersistedDomain,
} from "../api/kdnaFeedback";
import { Icon } from "./Icon";
import { LineIllustration } from "./LineIllustration";
import { PageAction, PageActions, PageBack, PageTitle } from "./PageShell";
import type { KdnaDomain } from "./KdnaNavigationModel";
import type { StudioDocument } from "./KdnaStudioTypes";
import "./KdnaDomainsView.css";

export type KdnaDomainsViewProps = {
  active: boolean;
  domains: KdnaDomain[];
  documents: StudioDocument[];
  persisted?: boolean;
  onChange: (next: KdnaDomain[]) => void;
  onBack: () => void;
  onCreate: (domain: KdnaDomain) => void;
  onOpenDocument: (document: StudioDocument) => void;
  onOpenInsights: (domainId: string) => void;
};

type DomainSource = KdnaDomain["sources"][number];
type DomainDraft = Omit<KdnaDomain, "id"> & { baseDocumentIds: string[] };
type View = { kind: "list" } | { kind: "detail"; id: string } | { kind: "edit"; id: string | null };
type Confirmation = { kind: "remove"; id: string } | { kind: "discard"; key: string };
const NEW_DRAFT = "__new-domain__";
const PAGE_SIZE = 10;
const emptyDraft = (): DomainDraft => ({ name: "", focus: "", sources: [], documentIds: [], baseDocumentIds: [] });
const copyDraft = (domain: KdnaDomain): DomainDraft => ({ name: domain.name, focus: domain.focus, sources: domain.sources.map(source => ({ ...source })), documentIds: [...domain.documentIds], baseDocumentIds: [...domain.documentIds], ...(domain.example ? { example: true } : {}) });
const mergeDocumentIds = (draft: DomainDraft, domain?: KdnaDomain) => {
  const removed = new Set(draft.baseDocumentIds.filter(id => !draft.documentIds.includes(id)));
  const added = draft.documentIds.filter(id => !draft.baseDocumentIds.includes(id));
  return [...new Set([...(domain?.documentIds ?? []).filter(id => !removed.has(id)), ...added])];
};
const normalizedName = (name: string) => name.trim().normalize("NFKC").replace(/\s+/g, " ").toLowerCase();
const newId = (prefix: string) => `${prefix}-${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`}`;

function Pagination({ page, total, onChange, ui }: { page: number; total: number; onChange: (page: number) => void; ui: DomainUi }) {
  if (total < 2) return null;
  return <div className="kdna-domains-pagination">
    <button type="button" disabled={page === 0} onClick={() => onChange(page - 1)}>{ui.previous}</button>
    <span>{ui.page(page + 1, total)}</span>
    <button type="button" disabled={page + 1 >= total} onClick={() => onChange(page + 1)}>{ui.next}</button>
  </div>;
}

/** Domain organization can run controlled or persisted via /v1/kdna/domains; this view never reads sources or invokes an Agent. */
export function KdnaDomainsView({ active, domains, documents, persisted = false, onChange, onBack, onCreate, onOpenDocument, onOpenInsights }: KdnaDomainsViewProps) {
  const { i18n } = useTranslation();
  const lang = i18n.resolvedLanguage || i18n.language || "zh";
  const isZh = lang.toLowerCase().startsWith("zh");
  const ui = getDomainUi(lang);
  const prefix = useId().replace(/:/g, "");
  const fieldId = (field: string) => `${prefix}-${field}`;
  const [view, setView] = useState<View>({ kind: "list" });
  // Retained drafts are separate from the parent's saved domains and survive every internal return.
  const [drafts, setDrafts] = useState<Record<string, DomainDraft>>({});
  const [expandedDrafts, setExpandedDrafts] = useState<Record<string, boolean>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [query, setQuery] = useState("");
  const [domainPage, setDomainPage] = useState(0);
  const [workPage, setWorkPage] = useState(0);
  const [linkedWorkPage, setLinkedWorkPage] = useState(0);
  const region = useRef<HTMLElement>(null);
  const keepButton = useRef<HTMLButtonElement>(null);
  const pendingFocus = useRef<string | null>(null);
  const confirmationTrigger = useRef<HTMLElement | null>(null);
  const restoreFocus = useRef<HTMLElement | null>(null);
  const persistedHydrated = useRef(false);
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  useEffect(() => {
    if (!persisted || !active || persistedHydrated.current) return;
    let live = true;
    void listPersistedDomains()
      .then((result) => {
        if (!live) return;
        persistedHydrated.current = true;
        if (result.ok && Array.isArray(result.domains)) {
          onChangeRef.current(result.domains);
        }
      })
      .catch(() => {
        // Keep current state cleanly if local sidecar is temporarily unreachable.
      });
    return () => { live = false; };
  }, [persisted, active]);
  const selected = view.kind !== "list" && view.id ? domains.find(domain => domain.id === view.id) : undefined;
  const draftKey = view.kind === "edit" ? view.id ?? NEW_DRAFT : "";
  const draft = drafts[draftKey];
  const missing = view.kind !== "list" && !!view.id && !selected;
  const availableDocuments = useMemo(() => {
    const unique = new Map<string, StudioDocument>();
    for (const document of documents) {
      const previous = unique.get(document.id);
      if (!previous || (document.version.localeCompare(previous.version, undefined, { numeric: true, sensitivity: "base" }) || document.updated.localeCompare(previous.updated)) > 0) unique.set(document.id, document);
    }
    return [...unique.values()];
  }, [documents]);
  const documentMap = useMemo(() => new Map(availableDocuments.map(document => [document.id, document])), [availableDocuments]);
  const filteredDocuments = availableDocuments.filter(document => `${document.title} ${document.author} ${document.summary}`.toLowerCase().includes(query.trim().toLowerCase()));
  const totalDomainPages = Math.max(1, Math.ceil(domains.length / PAGE_SIZE));
  const currentDomainPage = Math.min(domainPage, totalDomainPages - 1);
  const totalWorkPages = Math.max(1, Math.ceil(filteredDocuments.length / PAGE_SIZE));
  const currentWorkPage = Math.min(workPage, totalWorkPages - 1);
  const effectiveDocumentIds = draft ? mergeDocumentIds(draft, selected) : selected?.documentIds ?? [];
  const extrasExpanded = expandedDrafts[draftKey] ?? !!(draft?.sources.length || effectiveDocumentIds.length);
  const unavailableIds = effectiveDocumentIds.filter(id => !documentMap.has(id));
  const linkedDocuments = (selected?.documentIds ?? []).map(id => documentMap.get(id)).filter((document): document is StudioDocument => !!document);
  const totalLinkedPages = Math.max(1, Math.ceil(linkedDocuments.length / PAGE_SIZE));
  const currentLinkedPage = Math.min(linkedWorkPage, totalLinkedPages - 1);
  const title = view.kind === "list" ? ui.title : view.kind === "edit" ? selected ? ui.editDomain : ui.newDomain : selected?.name ?? ui.title;
  const createLabel = selected?.focus.trim() ? ui.createFromQuestion : ui.createWork;

  // Focus with the committed DOM, before another user action can select a field.
  // A deferred frame could steal focus mid-input and put one field's text into another.
  useLayoutEffect(() => {
    if (!active) return;
    if (confirmation) { keepButton.current?.focus(); return; }
    if (restoreFocus.current?.isConnected) { restoreFocus.current.focus(); restoreFocus.current = null; return; }
    restoreFocus.current = null;
    const target = pendingFocus.current;
    pendingFocus.current = null;
    if (target) document.getElementById(target)?.focus({ preventScroll: true });
    else if (view.kind === "edit") document.getElementById(`${prefix}-name`)?.focus({ preventScroll: true });
    else region.current?.focus({ preventScroll: true });
  }, [active, view.kind, view.kind === "list" ? "" : view.id, confirmation, prefix]);

  useLayoutEffect(() => {
    if (!active || !pendingFocus.current) return;
    const target = pendingFocus.current;
    pendingFocus.current = null;
    document.getElementById(target)?.focus({ preventScroll: true });
  });
  const focusField = (key: string) => { pendingFocus.current = fieldId(key); };
  const clearFeedback = () => { setErrors({}); setError(""); setNotice(""); setConfirmation(null); };
  const updateDraft = (update: (current: DomainDraft) => DomainDraft) => {
    setDrafts(current => ({ ...current, [draftKey]: update(current[draftKey] ?? emptyDraft()) }));
    setError("");
  };
  const openEditor = (domain?: KdnaDomain, target?: "works" | "sources") => {
    const key = domain?.id ?? NEW_DRAFT;
    setDrafts(current => ({ ...current, [key]: current[key] ?? (domain ? copyDraft(domain) : emptyDraft()) }));
    if (target) setExpandedDrafts(current => ({ ...current, [key]: true }));
    clearFeedback(); setQuery(""); setWorkPage(0);
    pendingFocus.current = fieldId(target === "works" ? "work-search" : target === "sources" ? "add-source" : "name");
    setView({ kind: "edit", id: domain?.id ?? null });
  };
  const returnFromEditor = () => { clearFeedback(); setView(selected ? { kind: "detail", id: selected.id } : { kind: "list" }); };
  const back = () => {
    if (confirmation) { cancelConfirmation(); return; }
    if (view.kind === "edit") returnFromEditor();
    else if (view.kind === "detail") { clearFeedback(); setView({ kind: "list" }); }
    else onBack();
  };
  const askConfirmation = (value: Confirmation) => {
    confirmationTrigger.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setError(""); setConfirmation(value);
  };
  const cancelConfirmation = () => {
    restoreFocus.current = confirmationTrigger.current;
    setConfirmation(null);
  };
  const dropDraft = (key: string) => {
    setDrafts(current => { const next = { ...current }; delete next[key]; return next; });
    setExpandedDrafts(current => { const next = { ...current }; delete next[key]; return next; });
  };
  const persistedSavedNotice = isZh ? "领域已持久化保存至本机。" : "Domain saved locally.";
  const persistedFooterNote = isZh
    ? "领域分组与关联记录已持久化保存至本机，重开窗口自动保留。"
    : "Domains and linked records are persisted locally and survive restarts.";

  const save = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!draft || missing || confirmation || busy) return;
    const nextErrors: Record<string, string> = {};
    if (!draft.name.trim()) nextErrors.name = ui.nameRequired;
    else if (domains.some(domain => domain.id !== (view.kind === "edit" ? view.id : null) && normalizedName(domain.name) === normalizedName(draft.name))) nextErrors.name = ui.nameDuplicate;
    const sources = draft.sources.filter(source => source.name.trim() || source.location.trim());
    sources.forEach(source => {
      if (!source.name.trim()) nextErrors[`source-name-${source.id}`] = ui.sourceNameRequired;
      if (!source.location.trim()) nextErrors[`source-location-${source.id}`] = ui.sourceLocationRequired;
    });
    setErrors(nextErrors);
    const firstError = Object.keys(nextErrors)[0];
    if (firstError) {
      if (firstError.startsWith("source-")) setExpandedDrafts(current => ({ ...current, [draftKey]: true }));
      focusField(firstError); return;
    }
    const next: KdnaDomain = { id: selected?.id ?? newId("domain"), name: draft.name.trim(), focus: draft.focus.trim(), sources: sources.map(source => ({ ...source, name: source.name.trim(), location: source.location.trim() })), documentIds: mergeDocumentIds(draft, selected), ...(draft.example ? { example: true } : {}) };
    if (!persisted) {
      try { onChange(selected ? domains.map(domain => domain.id === next.id ? next : domain) : [...domains, next]); }
      catch { setError(ui.saveFailed); return; }
      dropDraft(draftKey); setError(""); setNotice(ui.saved); setView({ kind: "detail", id: next.id });
      return;
    }
    setBusy(true);
    setError("");
    const request = selected
      ? updatePersistedDomain(selected.id, next)
      : createPersistedDomain(next);
    void request
      .then((result) => {
        if (!result.ok || !result.domain) {
          setError(result.code === "KDNA_DOMAIN_DUPLICATE" ? ui.nameDuplicate : ui.saveFailed);
          return;
        }
        const saved = result.domain;
        const nextList = Array.isArray(result.domains)
          ? result.domains
          : selected
            ? domains.map(domain => domain.id === saved.id ? saved : domain)
            : [...domains, saved];
        onChange(nextList);
        dropDraft(draftKey);
        setError("");
        setNotice(persistedSavedNotice);
        setView({ kind: "detail", id: saved.id });
      })
      .catch(() => {
        setError(ui.saveFailed);
      })
      .finally(() => {
        setBusy(false);
      });
  };
  const confirm = () => {
    if (!confirmation || busy) return;
    if (confirmation.kind === "discard") {
      dropDraft(confirmation.key); setConfirmation(null); setErrors({}); setError("");
      setView(selected ? { kind: "detail", id: selected.id } : { kind: "list" });
      return;
    }
    const removingId = confirmation.id;
    if (!persisted) {
      try { onChange(domains.filter(domain => domain.id !== removingId)); }
      catch { setError(ui.removeFailed); return; }
      dropDraft(removingId); setConfirmation(null); setNotice(ui.removed); setError(""); setView({ kind: "list" });
      return;
    }
    setBusy(true);
    setError("");
    void deletePersistedDomain(removingId)
      .then((result) => {
        if (!result.ok) {
          setError(ui.removeFailed);
          return;
        }
        const nextList = Array.isArray(result.domains)
          ? result.domains
          : domains.filter(domain => domain.id !== removingId);
        onChange(nextList);
        dropDraft(removingId);
        setConfirmation(null);
        setNotice(ui.removed);
        setError("");
        setView({ kind: "list" });
      })
      .catch(() => {
        setError(ui.removeFailed);
      })
      .finally(() => {
        setBusy(false);
      });
  };
  const updateSource = (id: string, update: Partial<DomainSource>) => updateDraft(current => ({ ...current, sources: current.sources.map(source => source.id === id ? { ...source, ...update } : source) }));
  const addSource = () => {
    const source: DomainSource = { id: newId("source"), kind: "folder", name: "", location: "" };
    updateDraft(current => ({ ...current, sources: [...current.sources, source] }));
    focusField(`source-name-${source.id}`);
  };
  const toggleDocument = (id: string) => updateDraft(current => {
    const currentIds = mergeDocumentIds(current, selected);
    return { ...current, baseDocumentIds: [...new Set([...current.baseDocumentIds, ...(selected?.documentIds ?? [])])], documentIds: currentIds.includes(id) ? currentIds.filter(value => value !== id) : [...currentIds, id] };
  });
  const fieldError = (key: string) => errors[key] ? <p id={fieldId(`${key}-error`)} className="kdna-domains-field-error" role="alert">{errors[key]}</p> : null;
  const errorDescription = (key: string) => errors[key] ? fieldId(`${key}-error`) : undefined;

  return <section ref={region} hidden={!active} tabIndex={-1} role="region" aria-label={title} className={`kdna-domains-view${view.kind === "list" && !domains.length && !drafts[NEW_DRAFT] ? " kdna-page-home" : ""}`} data-testid="kdna-domains-view">
    {active && <>
      <PageTitle>{title}</PageTitle>
      <PageBack label={view.kind === "list" ? ui.backHome : view.kind === "edit" && selected ? ui.backDomain : ui.backDomains} onClick={back}/>
      <PageActions>
        {view.kind === "list" && domains.length > 0 && <PageAction label={ui.newDomain} className="kdna-domains-toolbar-button" onClick={() => openEditor()}><Icon name="plus" size={15}/><span>{ui.newDomain}</span></PageAction>}
        {view.kind === "edit" && draft && !missing && <button type="submit" form={fieldId("form")} className="kdna-domains-toolbar-button kdna-domains-primary" disabled={!!confirmation || busy}>{ui.saveDomain}</button>}
        {view.kind === "detail" && selected && <>
          {selected.documentIds.length > 0 && <PageAction label={createLabel} className="kdna-domains-toolbar-button kdna-domains-create-action" onClick={() => onCreate(selected)}><Icon name="plus" size={15}/><span>{createLabel}</span></PageAction>}
          <PageAction label={drafts[selected.id] ? ui.continueEditing : ui.editDomain} className="kdna-domains-toolbar-button" onClick={() => openEditor(selected)}><Icon name="pencil" size={15}/></PageAction>
          <PageAction label={ui.removeDomain} className="kdna-domains-toolbar-button" onClick={() => askConfirmation({ kind: "remove", id: selected.id })}><Icon name="trash" size={15}/></PageAction>
        </>}
      </PageActions>
    </>}

    {confirmation && <section className="kdna-domains-confirmation" aria-labelledby={fieldId("confirmation-title")} onKeyDown={event => { if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); cancelConfirmation(); } }}>
      <h2 id={fieldId("confirmation-title")}>{confirmation.kind === "remove" ? ui.removeTitle(domains.find(domain => domain.id === confirmation.id)?.name ?? "") : ui.discardTitle}</h2>
      <p>{confirmation.kind === "remove" ? ui.removeBody : ui.discardBody}</p>
      {confirmation.kind === "remove" && drafts[confirmation.id] && <p>{ui.removeDraftWarning}</p>}
      <div className="kdna-domains-form-actions"><button ref={keepButton} type="button" className="kdna-domains-secondary" onClick={cancelConfirmation}>{confirmation.kind === "remove" ? ui.keepDomain : ui.keepEditing}</button><button type="button" className="kdna-domains-danger" onClick={confirm}>{confirmation.kind === "remove" ? ui.removeDomain : ui.discardConfirm}</button></div>
    </section>}
    {error && <p className="kdna-domains-error" role="alert">{error}</p>}
    {notice && <p className="kdna-domains-notice" role="status">{notice}</p>}

    {missing ? <div className="kdna-domains-missing"><h2>{ui.missingTitle}</h2><p>{ui.missingBody}</p><button type="button" className="kdna-domains-secondary" onClick={() => { clearFeedback(); setView({ kind: "list" }); }}>{ui.backDomains}</button></div> : <>
      {view.kind === "list" && <>
        {drafts[NEW_DRAFT] && <button type="button" className="kdna-domains-resume" onClick={() => openEditor()}><Icon name="pencil" size={17}/><span><strong>{drafts[NEW_DRAFT].name.trim() || ui.newDraft}</strong><small>{ui.resumeNew}</small></span><Icon name="chevronRight" size={16}/></button>}
        {domains.length > 0 ? <section className="kdna-domains-list" aria-labelledby={fieldId("list-title")}>
          <h2 id={fieldId("list-title")}>{ui.yourDomains}</h2>
          {domains.slice(currentDomainPage * PAGE_SIZE, (currentDomainPage + 1) * PAGE_SIZE).map(domain => <button key={domain.id} type="button" className="kdna-domains-row" onClick={() => { clearFeedback(); setLinkedWorkPage(0); setView({ kind: "detail", id: domain.id }); }}>
            <span className="kdna-domains-row-icon"><Icon name="branch" size={20}/></span>
            <span className="kdna-domains-row-content"><strong>{domain.name}{domain.example && <span className="kdna-domains-tag">{ui.example}</span>}</strong><span>{domain.focus || ui.noFocus}</span><small>{ui.workCount(domain.documentIds.length)}{domain.sources.length > 0 && <> · {ui.sourceCount(domain.sources.length)}</>}{drafts[domain.id] && <> · {ui.pendingEdit}</>}</small></span>
            <Icon name="chevronRight" size={17}/>
          </button>)}
          <Pagination page={currentDomainPage} total={totalDomainPages} onChange={setDomainPage} ui={ui}/>
        </section> : !drafts[NEW_DRAFT] && <>
          <div className="kdna-domains-introduction kdna-page-intro kdna-page-intro--center">
            <LineIllustration name="goal-path" className="kdna-page-intro-illustration"/>
            <div className="kdna-page-intro-copy"><h2 className="kdna-page-intro-title">{ui.introduction}</h2><p className="kdna-page-intro-description">{ui.introductionBody}</p><div className="kdna-page-intro-actions"><button type="button" className="kdna-page-primary" onClick={() => openEditor()}><Icon name="plus" size={16}/>{ui.newDomain}</button></div></div>
          </div>
        </>}
      </>}

      {view.kind === "detail" && selected && <div className="kdna-domains-detail">
        <div className="kdna-domains-focus"><span>{ui.domainFocus}{selected.example && <span className="kdna-domains-tag">{ui.example}</span>}</span><p>{selected.focus || ui.focusEmpty}</p>{drafts[selected.id] && <small>{ui.pendingEdit}</small>}</div>
        <section className="kdna-domains-section"><div className="kdna-domains-section-heading"><h2>{ui.works}</h2><button type="button" className="kdna-domains-text-button" onClick={() => openEditor(selected, "works")}><Icon name="plus" size={14}/>{ui.linkWorks}</button></div>
          {selected.documentIds.length === 0 && <div className="kdna-domains-first-work"><p>{ui.noWorks}</p><button type="button" className="kdna-domains-secondary" onClick={() => onCreate(selected)}><Icon name="plus" size={15}/>{createLabel}</button></div>}
          {linkedDocuments.slice(currentLinkedPage * PAGE_SIZE, (currentLinkedPage + 1) * PAGE_SIZE).map(document => <button key={document.id} type="button" className="kdna-domains-work-row" aria-label={ui.openWork(document.title)} onClick={() => onOpenDocument(document)}><Icon name="book" size={19}/><span><strong>{document.title}{document.example && <span className="kdna-domains-tag">{ui.example}</span>}</strong>{document.summary && <span>{document.summary}</span>}<small>{document.author} · {document.stage === "draft" ? ui.draft : ui.savedWork} · {document.version}</small></span><Icon name="chevronRight" size={16}/></button>)}
          <Pagination page={currentLinkedPage} total={totalLinkedPages} onChange={setLinkedWorkPage} ui={ui}/>
          {unavailableIds.length > 0 && <p className="kdna-domains-empty-line">{ui.unavailableWorks(unavailableIds.length)}</p>}
          <p className="kdna-domains-section-intro kdna-domains-relation-hint">{ui.worksHint}</p>
        </section>
        <section className="kdna-domains-section"><div className="kdna-domains-section-heading"><h2>{ui.sources}</h2><button type="button" className="kdna-domains-text-button" onClick={() => openEditor(selected, "sources")}><Icon name="plus" size={14}/>{ui.addSource}</button></div>
          {selected.sources.length === 0 ? <p className="kdna-domains-empty-line">{ui.noSources}</p> : <><p className="kdna-domains-section-intro">{ui.locationOnly}</p><ul className="kdna-domains-source-list">{selected.sources.map(source => <li key={source.id}><Icon name={source.kind === "folder" ? "folder" : "file"} size={18}/><span><strong>{source.name}</strong><span>{source.location}</span></span><small>{ui.sourceKinds[source.kind]}</small></li>)}</ul></>}
        </section>
        <div className="kdna-domains-insights"><p>{ui.insightsHint}</p><button type="button" className="kdna-domains-text-button" onClick={() => onOpenInsights(selected.id)}>{ui.insights}<Icon name="chevronRight" size={15}/></button></div>
      </div>}

      {view.kind === "edit" && draft && <form id={fieldId("form")} className="kdna-domains-editor" onSubmit={save} noValidate onKeyDown={event => { if ((event.metaKey || event.ctrlKey) && event.key === "Enter" && event.target instanceof HTMLTextAreaElement) { event.preventDefault(); event.currentTarget.requestSubmit(); } }}>
        <p className="kdna-domains-editor-intro">{selected ? ui.editIntro : ui.editorIntro}</p>
        <div className="kdna-domains-field"><label htmlFor={fieldId("name")}>{ui.nameLabel}</label><input id={fieldId("name")} name="domain-name" autoComplete="off" value={draft.name} onChange={event => updateDraft(current => ({ ...current, name: event.target.value }))} placeholder={ui.namePlaceholder} aria-invalid={!!errors.name} aria-describedby={errorDescription("name")}/>{fieldError("name")}</div>
        <div className="kdna-domains-field"><label htmlFor={fieldId("focus")}>{ui.focusLabel}<span>{ui.optional}</span></label><textarea id={fieldId("focus")} name="domain-focus" rows={3} value={draft.focus} onChange={event => updateDraft(current => ({ ...current, focus: event.target.value }))} placeholder={ui.focusPlaceholder} aria-describedby={fieldId("focus-help")}/><p id={fieldId("focus-help")} className="kdna-domains-field-hint">{ui.focusHint}</p></div>
        {!selected && <details className="kdna-domains-templates"><summary>{ui.templateLabel}</summary><p>{ui.templateHint}</p><dl>{ui.templates.map(template => <div key={template.name}><dt>{template.name}</dt><dd>{template.focus}</dd></div>)}</dl></details>}
        <div className="kdna-domains-optional">
          <button type="button" className="kdna-domains-optional-toggle" aria-expanded={extrasExpanded} aria-controls={fieldId("optional-fields")} onClick={() => setExpandedDrafts(current => ({ ...current, [draftKey]: !extrasExpanded }))}><span>{ui.optionalDetails}<small>{ui.optional}</small></span><Icon name="chevronRight" size={16}/></button>
          <div id={fieldId("optional-fields")} hidden={!extrasExpanded}>
        <section className="kdna-domains-editor-section" aria-labelledby={fieldId("sources-title")}><div className="kdna-domains-section-heading"><h2 id={fieldId("sources-title")}>{ui.sources}<span>{ui.optional}</span></h2><button id={fieldId("add-source")} type="button" className="kdna-domains-text-button" onClick={addSource}><Icon name="plus" size={14}/>{ui.addSource}</button></div><p className="kdna-domains-section-intro">{ui.sourceIntro}</p>
          {draft.sources.map((source, index) => <fieldset key={source.id} className="kdna-domains-source-editor"><legend>{ui.sourceNumber(index + 1)}</legend><button type="button" className="kdna-domains-source-remove" aria-label={ui.removeSource(source.name)} title={ui.removeSource(source.name)} onClick={() => { updateDraft(current => ({ ...current, sources: current.sources.filter(item => item.id !== source.id) })); focusField("add-source"); }}><Icon name="x" size={16}/></button>
            <div className="kdna-domains-source-fields"><div className="kdna-domains-field"><label htmlFor={fieldId(`source-name-${source.id}`)}>{ui.sourceName}</label><input id={fieldId(`source-name-${source.id}`)} name={`source-name-${source.id}`} autoComplete="off" value={source.name} onChange={event => updateSource(source.id, { name: event.target.value })} placeholder={ui.sourceNamePlaceholder} aria-invalid={!!errors[`source-name-${source.id}`]} aria-describedby={errorDescription(`source-name-${source.id}`)}/>{fieldError(`source-name-${source.id}`)}</div>
              <div className="kdna-domains-field"><label htmlFor={fieldId(`source-kind-${source.id}`)}>{ui.sourceKind}</label><select id={fieldId(`source-kind-${source.id}`)} name={`source-kind-${source.id}`} value={source.kind} onChange={event => updateSource(source.id, { kind: event.target.value as DomainSource["kind"] })}>{(["folder", "file", "link"] as const).map(kind => <option key={kind} value={kind}>{ui.sourceKinds[kind]}</option>)}</select></div>
              <div className="kdna-domains-field kdna-domains-location-field"><label htmlFor={fieldId(`source-location-${source.id}`)}>{ui.sourceLocation}</label><input id={fieldId(`source-location-${source.id}`)} name={`source-location-${source.id}`} autoComplete="off" spellCheck={false} value={source.location} onChange={event => updateSource(source.id, { location: event.target.value })} placeholder={ui.sourceLocationPlaceholder} aria-invalid={!!errors[`source-location-${source.id}`]} aria-describedby={errorDescription(`source-location-${source.id}`)}/>{fieldError(`source-location-${source.id}`)}</div></div>
          </fieldset>)}
        </section>
        <fieldset className="kdna-domains-editor-section kdna-domains-work-picker"><legend>{ui.chooseWorks}<span>{ui.optional}</span></legend><p className="kdna-domains-section-intro">{ui.chooseWorksHint}</p>
          {availableDocuments.length > 0 ? <><div className="kdna-domains-search"><Icon name="search" size={16}/><input id={fieldId("work-search")} type="search" name="domain-work-search" autoComplete="off" aria-label={ui.searchWorks} value={query} onChange={event => { setQuery(event.target.value); setWorkPage(0); }} placeholder={ui.searchPlaceholder}/></div>
            {filteredDocuments.length === 0 && <p className="kdna-domains-empty-line">{ui.noMatches}</p>}
            {filteredDocuments.slice(currentWorkPage * PAGE_SIZE, (currentWorkPage + 1) * PAGE_SIZE).map(document => <label key={document.id} className="kdna-domains-work-option"><input type="checkbox" checked={effectiveDocumentIds.includes(document.id)} onChange={() => toggleDocument(document.id)}/><span><strong>{document.title}{document.example && <span className="kdna-domains-tag">{ui.example}</span>}</strong><small>{document.author} · {document.stage === "draft" ? ui.draft : ui.savedWork} · {document.version}</small></span></label>)}
            <Pagination page={currentWorkPage} total={totalWorkPages} onChange={setWorkPage} ui={ui}/></> : <p id={fieldId("work-search")} tabIndex={-1} className="kdna-domains-empty-line">{ui.noDocuments}</p>}
          {unavailableIds.length > 0 && <div className="kdna-domains-unavailable"><p>{ui.unavailableWorks(unavailableIds.length)}</p><button type="button" className="kdna-domains-text-button" onClick={() => updateDraft(current => ({ ...current, baseDocumentIds: [...new Set([...current.baseDocumentIds, ...(selected?.documentIds ?? [])])], documentIds: mergeDocumentIds(current, selected).filter(id => documentMap.has(id)) }))}>{ui.unlinkUnavailable}</button></div>}
        </fieldset>
          </div>
        </div>
        <div className="kdna-domains-editor-footer"><button type="button" className="kdna-domains-secondary" onClick={returnFromEditor}>{ui.keepForLater}</button><button type="button" className="kdna-domains-text-button" onClick={() => askConfirmation({ kind: "discard", key: draftKey })}>{ui.discard}</button></div>
      </form>}
    </>}
    <p className={persisted ? "kdna-domains-window-note kdna-domains-persisted-note" : "kdna-domains-window-note"} data-testid="kdna-domains-persistence-note">{persisted ? persistedFooterNote : ui.windowNote}</p>
  </section>;
}
