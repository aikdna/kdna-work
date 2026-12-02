import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { getInsightsUi, type InsightExample } from "../locales/kdnaInsightsUi";
import { Icon } from "./Icon";
import { LineIllustration } from "./LineIllustration";
import { PageBack, PageTitle } from "./PageShell";
import type { KdnaDomain, KdnaInsightDraft } from "./KdnaNavigationModel";
import type { StudioDocument } from "./KdnaStudioTypes";
import "./KdnaInsightsView.css";

export type { KdnaInsightDraft } from "./KdnaNavigationModel";

type InsightStatus = "pending" | "kept" | "later" | "ignored";
type Interpretation = Pick<InsightExample, "question" | "judgment" | "why" | "conditions"> & { answer: string };
type DraftDestination = { title: string; targetId: string; error?: "titleRequired" | "targetChanged" | "draftError" };
type InsightState = {
  status: InsightStatus; expanded: boolean; domainId?: string;
  interpretation?: Interpretation; editor?: Interpretation; editInvalid?: boolean;
  detailsExpanded?: boolean; editorDetailsExpanded?: boolean; actionsExpanded?: boolean;
  destination?: DraftDestination;
};
type Props = {
  active: boolean; domains: KdnaDomain[]; documents: StudioDocument[]; filterDomainId?: string;
  onBack: () => void; onDraft: (draft: KdnaInsightDraft) => void; onManageDomains: () => void;
};

const ALL_DOMAINS = "__all_domains__";
const NO_DOMAIN = "__no_domain__";
const STATUSES: InsightStatus[] = ["pending", "kept", "later", "ignored"];
const initialState = (): InsightState => ({ status: "pending", expanded: false });
const initialInterpretation = (example: InsightExample): Interpretation => ({
  question: example.question, judgment: example.judgment, why: example.why, conditions: example.conditions, answer: "",
});

/** Local, explicitly opened examples. No session extraction, model call or protocol write. */
export function KdnaInsightsView({ active, domains, documents, filterDomainId, onBack, onDraft, onManageDomains }: Props) {
  const { i18n } = useTranslation();
  const ui = getInsightsUi(i18n.language);
  const firstExample = ui.examples[0];
  const prefix = useId();
  const [step, setStep] = useState<"intro" | "setup" | "examples">("intro");
  const [generationDomainId, setGenerationDomainId] = useState(filterDomainId || "");
  const [records, setRecords] = useState<Record<string, InsightState>>({});
  const [statusFilter, setStatusFilter] = useState<"all" | InsightStatus>("all");
  const [domainFilter, setDomainFilter] = useState(filterDomainId || ALL_DOMAINS);
  const [notice, setNotice] = useState<"changed" | "editCancelled" | "editSaved" | "draftOpened" | "">("");
  const statusControl = useRef<HTMLSelectElement>(null);
  const domainControl = useRef<HTMLSelectElement>(null);
  const listHeading = useRef<HTMLHeadingElement>(null);
  const section = useRef<HTMLElement>(null);
  const pendingFocus = useRef<(() => HTMLElement | null | undefined) | null>(null);

  // Navigation changes the supplied filter; changing modes with the same prop preserves local work.
  useEffect(() => {
    setDomainFilter(filterDomainId || ALL_DOMAINS);
    if (filterDomainId) setGenerationDomainId(filterDomainId);
  }, [filterDomainId]);
  useLayoutEffect(() => {
    const find = pendingFocus.current;
    pendingFocus.current = null;
    if (active) find?.()?.focus();
  });

  const targets = useMemo(() => {
    const seen = new Set<string>();
    return documents.filter(document => {
      if (document.relation !== "mine" || document.example !== true || seen.has(document.id)) return false;
      seen.add(document.id); return true;
    });
  }, [documents]);
  const effectiveDomain = domainFilter === ALL_DOMAINS || domainFilter === NO_DOMAIN || domains.some(domain => domain.id === domainFilter)
    ? domainFilter : ALL_DOMAINS;
  const shown = ui.examples.filter(example => {
    const record = records[example.id];
    const domainId = domains.some(domain => domain.id === record?.domainId) ? record?.domainId : undefined;
    return record && (statusFilter === "all" || statusFilter === record.status)
      && (effectiveDomain === ALL_DOMAINS || (effectiveDomain === NO_DOMAIN ? !domainId : domainId === effectiveDomain));
  });
  const patch = (id: string, change: Partial<InsightState>) => setRecords(previous => ({
    ...previous, [id]: { ...(previous[id] || initialState()), ...change },
  }));
  // Resolve the target after React commits newly opened controls, never while this page is hidden.
  const focusLater = (find: () => HTMLElement | null | undefined) => { pendingFocus.current = find; };
  const fieldId = (id: string, field: string) => `${prefix}-${id}-${field}`;
  const focusField = (id: string, field: string) => focusLater(() => section.current?.ownerDocument.getElementById(fieldId(id, field)));
  const showSetup = () => { setStep("setup"); setNotice(""); focusField("setup", domains.length ? "domain" : "create-domain"); };
  const showIntro = () => { setStep("intro"); setNotice(""); focusField("setup", "open"); };
  const leaveExamples = () => { setStep("setup"); setNotice(""); focusField("examples", "show"); };
  const showExamples = () => {
    setRecords(previous => Object.fromEntries(ui.examples.map(example => [example.id,
      previous[example.id] || { ...initialState(), expanded: example.id === firstExample.id },
    ])));
    setStep("examples"); setStatusFilter("all"); setDomainFilter(ALL_DOMAINS); setNotice("");
    focusLater(() => listHeading.current);
  };
  const changeStatus = (id: string, status: InsightStatus) => {
    patch(id, { status }); setNotice("changed");
    if (statusFilter !== "all" && statusFilter !== status) focusLater(() => statusControl.current);
    else focusField(id, "toggle");
  };
  const cancelEdit = (id: string) => {
    patch(id, { editor: undefined, editInvalid: false }); setNotice("editCancelled"); focusField(id, "edit");
  };
  const applyEdit = (event: FormEvent<HTMLFormElement>, id: string, editor: Interpretation) => {
    event.preventDefault();
    const missing = (["question", "judgment", "why", "conditions"] as const).find(field => !editor[field].trim());
    if (missing) { patch(id, { editInvalid: true, ...(missing !== "judgment" ? { editorDetailsExpanded: true } : {}) }); focusField(id, missing); return; }
    patch(id, { interpretation: { ...editor }, editor: undefined, editInvalid: false });
    setNotice("editSaved"); focusField(id, "edit");
  };
  const formKeys = (event: KeyboardEvent<HTMLFormElement>, cancel: () => void) => {
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); cancel(); }
    else if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) { event.preventDefault(); event.currentTarget.requestSubmit(); }
  };
  const submitDraft = (event: FormEvent<HTMLFormElement>, example: InsightExample, record: InsightState, interpretation: Interpretation) => {
    event.preventDefault();
    const destination = record.destination;
    if (!destination || record.status === "ignored" || record.editor) return;
    const target = destination.targetId ? targets.find(document => document.id === destination.targetId) : undefined;
    // Recheck at submission: a stale or forged selection can never write synthetic content to a real work.
    if (destination.targetId && !target) {
      patch(example.id, { destination: { ...destination, error: "targetChanged" } }); focusField(example.id, "destination"); return;
    }
    if (!target && !destination.title.trim()) {
      patch(example.id, { destination: { ...destination, error: "titleRequired" } }); focusField(example.id, "title"); return;
    }
    const answer = interpretation.answer.trim() || ui.unanswered;
    const source = [ui.sourceType, example.context, `${ui.quote}: ${example.quote}`, ui.unconfirmed,
      `${ui.unresolved}: ${example.clarify}`, `${ui.exampleAnswer}: ${answer}`].join("\n\n");
    const conditions = `${interpretation.conditions.trim()}\n\n${ui.unresolved}: ${example.clarify}\n${ui.answer}: ${answer}`;
    try {
      onDraft({ title: target?.title || destination.title.trim(), question: interpretation.question.trim(), judgment: interpretation.judgment.trim(),
        why: interpretation.why.trim(), conditions, source, example: true, targetDocumentId: target?.id,
        domainId: domains.some(domain => domain.id === record.domainId) ? record.domainId : undefined });
      patch(example.id, { status: "kept", destination: undefined }); setNotice("draftOpened");
      if (statusFilter !== "all" && statusFilter !== "kept") focusLater(() => statusControl.current);
      else focusField(example.id, "draft");
    } catch {
      patch(example.id, { destination: { ...destination, error: "draftError" } });
    }
  };

  return <section ref={section} hidden={!active} className={`kdna-insights is-${step}${step === "intro" ? " kdna-page-home" : ""}`} data-testid="kdna-insights">
    {active && <>
      <PageBack label={step === "intro" ? ui.back : step === "setup" ? ui.backToInsights : ui.backToSetup}
        onClick={step === "intro" ? onBack : step === "setup" ? showIntro : leaveExamples}/>
      <PageTitle>{step === "intro" ? ui.title : step === "setup" ? ui.generate : ui.examplesTitle}</PageTitle>
    </>}
    {step === "intro" ? <header className="kdna-insights-intro kdna-page-intro kdna-page-intro--center" data-testid="insights-intro">
      <LineIllustration name="interview-notes" className="kdna-page-intro-illustration"/>
      <h2 className="kdna-page-intro-title">{ui.heading}</h2><p className="kdna-page-intro-description">{ui.introduction}</p>
      <div className="kdna-page-intro-actions"><button type="button" className="kdna-page-primary" id={fieldId("setup", "open")} onClick={showSetup} data-testid="insights-generate">{ui.generate}<Icon name="chevronRight" size={15}/></button></div>
    </header> : step === "setup" ? <div className="kdna-insights-setup" data-testid="insights-setup">
      <p className="kdna-insights-setup-introduction">{ui.setupIntroduction}</p>
      {domains.length > 0 ? <label className="kdna-insights-field" htmlFor={fieldId("setup", "domain")}><span>{ui.generationDomain}</span>
        <select id={fieldId("setup", "domain")} value={domains.some(domain => domain.id === generationDomainId) ? generationDomainId : ""}
          onChange={event => setGenerationDomainId(event.target.value)}>
          <option value="">{ui.chooseDomain}</option>{domains.map(domain => <option key={domain.id} value={domain.id}>{domain.name}</option>)}
        </select>
      </label> : <div className="kdna-insights-setup-domain-empty">
        <h2>{ui.generationDomain}</h2><p>{ui.noDomains}</p>
        <button type="button" className="kdna-insights-secondary" id={fieldId("setup", "create-domain")} onClick={onManageDomains} data-testid="insights-create-domain">{ui.createDomain}</button>
      </div>}
      <label className="kdna-insights-field" htmlFor={fieldId("setup", "conversations")}><span>{ui.conversations}</span>
        <select id={fieldId("setup", "conversations")} disabled aria-describedby={fieldId("setup", "unavailable")}><option>{ui.conversationsUnavailable}</option></select>
      </label>
      <p className="kdna-insights-setup-note" id={fieldId("setup", "unavailable")}>{ui.conversationsNotice}</p>
      <div className="kdna-insights-form-actions">
        <button type="button" className="kdna-insights-secondary" onClick={showIntro}>{ui.cancel}</button>
        <button type="button" className="kdna-insights-primary" disabled aria-describedby={fieldId("setup", "unavailable")} data-testid="insights-run-generation">{ui.generate}</button>
      </div>
      <div className="kdna-insights-setup-examples"><button type="button" className="kdna-insights-text" id={fieldId("examples", "show")} onClick={showExamples} data-testid="insights-show-examples">{ui.showExamples}</button></div>
    </div> : <>
      <p className="kdna-insights-results-introduction">{ui.compactIntroduction}</p>
      <p className="kdna-insights-status" role="status" aria-live="polite">{notice ? ui[notice] : ""}</p>
      <div className="kdna-insights-example-note"><p><span>{ui.example}</span>{ui.exampleNotice}</p></div>
      <div className="kdna-insights-filters">
        <h3 ref={listHeading} tabIndex={-1}>{shown.length} <span>{ui.countUnit}</span></h3>
        <label><span>{ui.stateFilter}</span><select ref={statusControl} value={statusFilter} onChange={event => setStatusFilter(event.target.value as "all" | InsightStatus)}>
          <option value="all">{ui.allStates}</option>{STATUSES.map(status => <option value={status} key={status}>{ui[status]}</option>)}
        </select></label>
        <label><span>{ui.domainFilter}</span><select ref={domainControl} value={effectiveDomain} onChange={event => setDomainFilter(event.target.value)}>
          <option value={ALL_DOMAINS}>{ui.allDomains}</option><option value={NO_DOMAIN}>{ui.unassigned}</option>
          {domains.map(domain => <option key={domain.id} value={domain.id}>{domain.name}</option>)}
        </select></label>
      </div>
      {shown.length === 0 && <div className="kdna-insights-no-matches"><p>{ui.noMatches}</p><button type="button" className="kdna-insights-text" onClick={() => { setStatusFilter("all"); setDomainFilter(ALL_DOMAINS); focusLater(() => listHeading.current); }}>{ui.resetFilters}</button></div>}
      <div className="kdna-insights-list">
        {shown.map(example => {
          const record = records[example.id];
          const interpretation = record.interpretation || initialInterpretation(example);
          const editor = record.editor;
          const destination = record.destination;
          const currentDomain = domains.find(domain => domain.id === record.domainId);
          const editField = (field: keyof Interpretation) => editor && <label className="kdna-insights-field" key={field} htmlFor={fieldId(example.id, field)}>
            <span>{field === "judgment" ? ui.interpretation : ui[field]}</span>
            <textarea id={fieldId(example.id, field)} name={field} value={editor[field]} rows={field === "question" ? 2 : 3} required={field !== "answer"}
              maxLength={field === "question" ? 500 : 4000} aria-invalid={record.editInvalid && field !== "answer" && !editor[field].trim() ? true : undefined}
              placeholder={field === "answer" ? ui.answerHint : undefined}
              onChange={event => patch(example.id, { editor: { ...editor, [field]: event.target.value }, editInvalid: false })}/>
          </label>;
          return <article className="kdna-insights-record" key={example.id} data-testid={`insight-${example.id}`}>
            <button type="button" className="kdna-insights-record-toggle" id={fieldId(example.id, "toggle")} data-testid={`insight-toggle-${example.id}`} aria-expanded={record.expanded} aria-controls={fieldId(example.id, "body")}
              onClick={() => patch(example.id, { expanded: !record.expanded })}>
              <span className="kdna-insights-record-heading"><span className="kdna-insights-record-meta"><span>{ui.example}</span><span>{ui[record.status]}</span>{currentDomain && <span>{currentDomain.name}</span>}</span>
                <strong>{example.title}</strong><span className="kdna-insights-record-context">{example.context}</span></span>
              <Icon name={record.expanded ? "chevronDown" : "chevronRight"} size={17}/>
            </button>
            <div hidden={!record.expanded} className="kdna-insights-record-body" id={fieldId(example.id, "body")}>
              <div className={`kdna-insights-evidence${editor ? " is-editing" : ""}`}>
                <div className="kdna-insights-source"><h4>{ui.quote}</h4><blockquote>{example.quote}</blockquote></div>
                {!editor && <div className="kdna-insights-interpretation"><h4>{ui.interpretation}</h4><p>{interpretation.judgment}</p></div>}
              </div>
              <p className="kdna-insights-keep-note">{ui.keepNotice}</p>
              {editor ? <form className="kdna-insights-editor" noValidate onSubmit={event => applyEdit(event, example.id, editor)} onKeyDown={event => formKeys(event, () => cancelEdit(example.id))}>
                {editField("judgment")}
                <button type="button" className="kdna-insights-disclosure" aria-expanded={!!record.editorDetailsExpanded} aria-controls={fieldId(example.id, "editor-details")}
                  onClick={() => patch(example.id, { editorDetailsExpanded: !record.editorDetailsExpanded })}><span>{ui.editDetails}<small>{ui.reviewPending}</small></span><Icon name="chevronDown" size={15}/></button>
                <div className="kdna-insights-disclosure-content" id={fieldId(example.id, "editor-details")} hidden={!record.editorDetailsExpanded}>
                  {(["question", "why", "conditions"] as const).map(editField)}
                  <p className="kdna-insights-review-question"><strong>{ui.clarify}</strong>{example.clarify}</p>
                  {editField("answer")}
                </div>
                {record.editInvalid && <p className="kdna-insights-error" role="alert">{ui.required}</p>}
                <div className="kdna-insights-form-actions"><button type="button" className="kdna-insights-secondary" onClick={() => cancelEdit(example.id)}>{ui.cancel}</button><button type="submit" className="kdna-insights-primary">{ui.apply}</button></div>
              </form> : <>
                {record.interpretation && <p className="kdna-insights-edited">{ui.edited}</p>}
                {!destination && <div className="kdna-insights-record-actions">
                  <button type="button" className="kdna-insights-text" id={fieldId(example.id, "edit")} onClick={() => { patch(example.id, { editor: { ...interpretation }, editInvalid: false, editorDetailsExpanded: false }); focusField(example.id, "judgment"); }}><Icon name="pencil" size={14}/>{ui.edit}</button>
                  {record.status === "ignored" ? <button type="button" className="kdna-insights-secondary" onClick={() => changeStatus(example.id, "pending")}>{ui.restore}</button> : <>
                    <button type="button" className={record.status === "kept" ? "kdna-insights-secondary" : "kdna-insights-primary"} disabled={record.status === "kept"} onClick={() => changeStatus(example.id, "kept")}>{record.status === "kept" ? ui.kept : ui.keep}</button>
                    <button type="button" className={record.status === "kept" ? "kdna-insights-primary" : "kdna-insights-secondary"} id={fieldId(example.id, "draft")}
                      onClick={() => { patch(example.id, { destination: { title: example.title, targetId: "" } }); focusField(example.id, "destination"); }}>{ui.draft}<Icon name="chevronRight" size={14}/></button>
                  </>}
                </div>}
                <div className="kdna-insights-details">
                  <button type="button" className="kdna-insights-disclosure" aria-expanded={!!record.detailsExpanded} aria-controls={fieldId(example.id, "details")}
                    onClick={() => patch(example.id, { detailsExpanded: !record.detailsExpanded })}><span>{ui.details}<small>{ui.reviewPending}</small></span><Icon name="chevronDown" size={15}/></button>
                  <div className="kdna-insights-disclosure-content" id={fieldId(example.id, "details")} hidden={!record.detailsExpanded}>
                    <div className="kdna-insights-detail-section"><h4>{ui.question}</h4><p>{interpretation.question}</p></div>
                    <div className="kdna-insights-detail-section"><h4>{ui.why}</h4><p>{interpretation.why}</p></div>
                    <div className="kdna-insights-detail-section"><h4>{ui.conditions}</h4><p>{interpretation.conditions}</p></div>
                    <div className="kdna-insights-clarification"><h4>{ui.clarify}</h4><p>{example.clarify}</p>{interpretation.answer.trim() && <><h4>{ui.answer}</h4><p>{interpretation.answer}</p></>}</div>
                  </div>
                </div>
                {!destination && <div className="kdna-insights-organize">
                  <button type="button" className="kdna-insights-disclosure" aria-expanded={!!record.actionsExpanded} aria-controls={fieldId(example.id, "organize")}
                    onClick={() => patch(example.id, { actionsExpanded: !record.actionsExpanded })}><span>{record.status === "ignored" ? ui.domain : ui.moreActions}</span><Icon name="chevronDown" size={15}/></button>
                  <div className="kdna-insights-disclosure-content" id={fieldId(example.id, "organize")} hidden={!record.actionsExpanded}>
                    {record.status !== "ignored" && <div className="kdna-insights-decisions">
                      <button type="button" className="kdna-insights-text" onClick={() => changeStatus(example.id, record.status === "later" ? "pending" : "later")}>{record.status === "later" ? ui.restore : ui.setAside}</button>
                      <button type="button" className="kdna-insights-text" onClick={() => changeStatus(example.id, "ignored")}>{ui.ignore}</button>
                    </div>}
                    <label className="kdna-insights-domain"><span>{ui.domain}</span><select value={currentDomain?.id || ""} onChange={event => {
                      const domainId = event.target.value || undefined; patch(example.id, { domainId });
                      if (effectiveDomain !== ALL_DOMAINS && effectiveDomain !== (domainId || NO_DOMAIN)) focusLater(() => domainControl.current);
                    }}><option value="">{ui.unassigned}</option>{domains.map(domain => <option key={domain.id} value={domain.id}>{domain.name}</option>)}</select></label>
                  </div>
                </div>}
              </>}
              {record.status !== "ignored" && destination && <form className="kdna-insights-destination" noValidate data-testid={`insight-draft-${example.id}`}
                onSubmit={event => submitDraft(event, example, record, interpretation)} onKeyDown={event => formKeys(event, () => { patch(example.id, { destination: undefined }); focusField(example.id, "draft"); })}>
                <h4>{ui.draftHeading}</h4><p>{ui.draftNotice}</p>
                <label className="kdna-insights-field" htmlFor={fieldId(example.id, "destination")}><span>{ui.destination}</span>
                  <select id={fieldId(example.id, "destination")} value={destination.targetId} name="draft-destination" onChange={event => patch(example.id, { destination: { ...destination, targetId: event.target.value, error: undefined } })}>
                    <option value="">{ui.newDocument}</option>
                    {destination.targetId && !targets.some(target => target.id === destination.targetId) && <option value={destination.targetId} disabled>{ui.targetChanged}</option>}
                    {targets.length > 0 && <optgroup label={ui.existingDocument}>{targets.map(document => <option key={document.id} value={document.id}>{document.title}</option>)}</optgroup>}
                  </select>
                </label>
                {!destination.targetId ? <label className="kdna-insights-field" htmlFor={fieldId(example.id, "title")}><span>{ui.draftTitle}</span><input id={fieldId(example.id, "title")} name="draft-title" value={destination.title} maxLength={120} required
                  aria-invalid={destination.error === "titleRequired" ? true : undefined} onChange={event => patch(example.id, { destination: { ...destination, title: event.target.value, error: undefined } })}/></label> : <p>{ui.existingNotice}</p>}
                {targets.length === 0 && <p className="kdna-insights-target-note">{ui.noTargets}</p>}
                {destination.error && <p className="kdna-insights-error" role="alert">{ui[destination.error]}</p>}
                <div className="kdna-insights-form-actions"><button type="button" className="kdna-insights-secondary" onClick={() => { patch(example.id, { destination: undefined }); focusField(example.id, "draft"); }}>{ui.cancel}</button><button type="submit" className="kdna-insights-primary">{ui.createDraft}<Icon name="chevronRight" size={14}/></button></div>
              </form>}
            </div>
          </article>;
        })}
      </div>
    </>}
  </section>;
}
