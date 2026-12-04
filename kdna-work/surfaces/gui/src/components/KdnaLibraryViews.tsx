import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { LineIllustration } from "./LineIllustration";
import type { StudioDocument } from "./KdnaStudioTypes";
import kdnaFileMark from "../assets/icons/files/file-kdna.svg";
import { getJourneyUi } from "../locales/kdnaJourneyUi";
import "./KdnaLibraryViews.css";

type DocumentGroup = { id: string; current: StudioDocument; versions: StudioDocument[] };
type Filter = "all" | "draft" | "mine" | "collected";
type ReaderTab = "read" | "sources" | "history";
type Selection = Record<string, { version: string; issues: string[] | null }>;

const FILTERS: Filter[] = ["all", "draft", "mine", "collected"];
const READER_TABS: ReaderTab[] = ["read", "sources", "history"];
const PAGE_SIZE = 30;

function groupDocuments(documents: StudioDocument[]): DocumentGroup[] {
  const groups = new Map<string, DocumentGroup>();
  for (const document of documents) {
    const group = groups.get(document.id);
    if (!group) groups.set(document.id, { id: document.id, current: document, versions: [document] });
    else if (!group.versions.some(version => version.version === document.version)) group.versions.push(document);
  }
  return [...groups.values()].map(group => {
    const versions = [...group.versions].sort((a, b) => b.version.localeCompare(a.version, undefined, { numeric: true, sensitivity: "base" }) || b.updated.localeCompare(a.updated));
    return { ...group, current: versions[0], versions };
  });
}

function paragraphs(value: string) {
  return value.split(/\n+/).filter(Boolean).map((paragraph, index) => <p key={index}>{paragraph}</p>);
}

function copySelection(selection: Selection): Selection {
  return Object.fromEntries(Object.entries(selection).map(([id, value]) => [id, {
    version: value.version, issues: value.issues === null ? null : [...value.issues],
  }]));
}

function decodeSelection(values: string[]): { selection: Selection; invalid: boolean } {
  const selection: Selection = {};
  let invalid = false;
  for (const value of values) {
    const match = /^(.*)@([^#]+)(?:#(.+))?$/.exec(value);
    if (!match || !match[1]) { invalid = true; continue; }
    const [, id, version, issue] = match;
    const previous = selection[id];
    if (!previous || previous.version !== version) selection[id] = { version, issues: issue ? [issue] : null };
    else if (!issue) selection[id] = { version, issues: null };
    else if (previous.issues !== null && !previous.issues.includes(issue)) previous.issues.push(issue);
  }
  return { selection, invalid };
}

/** A content library for frontend documents. It neither reads nor modifies the real catalog. */
export function KdnaLibraryView({ documents, onOpen, onCreate, onOpenFiles, personalDocumentId, personalHidden, onRestorePersonal, controls }: {
  documents: StudioDocument[];
  onOpen: (document: StudioDocument) => void;
  onCreate: () => void;
  onOpenFiles: () => void;
  controls?: ReactNode;
  personalDocumentId?: string;
  personalHidden?: boolean;
  onRestorePersonal?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const journeyUi = getJourneyUi(i18n.language);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [page, setPage] = useState(0);
  const searchRef = useRef<HTMLInputElement>(null);
  const groups = useMemo(() => groupDocuments(documents), [documents]);
  const filtered = useMemo(() => {
    const search = query.trim().toLocaleLowerCase();
    return groups.flatMap(group => {
      const document = filter === "draft" ? group.versions.find(version => version.stage === "draft") : group.current;
      if (!document) return [];
      if (filter === "mine" && document.relation !== "mine") return [];
      if (filter === "collected" && document.relation !== "collected") return [];
      const matches = !search || group.versions.some(version => [version.title, version.summary, version.domain, ...(version.domains || []), version.author,
        ...version.issues.flatMap(issue => [issue.question, issue.judgment, issue.why, issue.conditions])]
        .join(" ").toLocaleLowerCase().includes(search));
      return matches ? [{ ...group, current: document }] : [];
    });
  }, [groups, query, filter]);
  useEffect(() => { setPage(0); }, [query, filter]);
  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const currentPage = Math.min(page, pageCount - 1);
  const visible = filtered.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE);
  const clearFilters = () => { setQuery(""); setFilter("all"); searchRef.current?.focus(); };

  return <section className={`kdna-library-view${groups.length ? " has-documents" : " kdna-page-home"}`} data-testid="kdna-library-view">
    <div className={`kdna-library-introduction kdna-page-intro ${groups.length ? "kdna-page-intro--compact" : "kdna-page-intro--center"}`}>
      {!groups.length && <LineIllustration name="judgment-library" className="kdna-page-intro-illustration" />}
      <div className="kdna-page-intro-copy">
        <h2 className="kdna-page-intro-title">{t(groups.length ? "kdnaLibrary.populatedHeading" : "kdnaLibrary.heading")}</h2>
        <p className="kdna-page-intro-description">{t(groups.length ? "kdnaLibrary.populatedIntroduction" : "kdnaLibrary.introduction")}</p>
        <div className="kdna-page-intro-actions">
          {!groups.length && <button type="button" className="kdna-page-primary" onClick={onCreate}><Icon name="plus" size={16} />{t("kdnaLibrary.create")}</button>}
          <button type="button" className="kdna-library-text-button" onClick={onOpenFiles}>
            <Icon name="folder" size={15} />{t("kdnaLibrary.openFiles")}<Icon name="chevronRight" size={14} />
          </button>
        </div>
      </div>
    </div>
    {controls}
    {!groups.length && <details className="kdna-library-example-disclosure">
      <summary>{t("kdnaLibrary.exampleHelp")}<Icon name="chevronDown" size={14}/></summary>
      <section className="kdna-library-content-example" aria-label={t("kdnaLibrary.exampleLabel")}>
      <div className="kdna-library-content-example-heading"><span>{t("kdnaLibrary.exampleLabel")}</span><h3>{t("kdnaLibrary.exampleQuestion")}</h3><p>{t("kdnaLibrary.exampleUse")}</p></div>
      <dl>{(["view", "reason", "situation"] as const).map(field => <div key={field}>
        <dt>{t(`kdnaLibrary.exampleFields.${field}.label`)}</dt><dd>{t(`kdnaLibrary.exampleFields.${field}.text`)}</dd>
      </div>)}</dl>
      </section>
    </details>}
    {!!groups.length && <><div className="kdna-library-toolbar">
      <div className="kdna-library-filters" role="group" aria-label={t("kdnaLibrary.filters")}>
        {FILTERS.map(value => <button type="button" key={value} aria-pressed={filter === value}
          data-testid={`kdna-library-filter-${value}`} onClick={() => setFilter(value)}>{t(`kdnaLibrary.${value}`)}</button>)}
      </div>
      <label className="kdna-library-search"><Icon name="search" size={16} />
        <input ref={searchRef} type="search" name="kdna-library-search" value={query} data-testid="kdna-library-search"
          onChange={event => setQuery(event.target.value)} placeholder={t("kdnaLibrary.search")}
          aria-label={t("kdnaLibrary.searchLabel")} autoComplete="off" />
      </label>
    </div>
    <p className="kdna-library-count" role="status">{t("kdnaLibrary.results", { count: filtered.length })}</p></>}
    {visible.length ? <ul className="kdna-library-list">
      {visible.map(group => <li key={group.id} className="kdna-library-item" data-testid="kdna-asset-row"
        data-document-id={group.id} data-version={group.current.version}>
        <div className="kdna-library-document-mark" aria-hidden="true"><span style={{ maskImage: `url("${kdnaFileMark}")`, WebkitMaskImage: `url("${kdnaFileMark}")` }} /></div>
        <div className="kdna-library-item-body" data-testid="kdna-library-item" data-document-id={group.id} data-version={group.current.version}>
          <button type="button" className="kdna-library-open" onClick={() => onOpen(group.current)}
            aria-label={t("kdnaLibrary.open", { title: group.current.title })}>
            <span className="kdna-library-item-heading"><strong>{group.current.title}</strong><Icon name="chevronRight" size={16} /></span>
            <span className="kdna-library-item-summary">{group.current.summary}</span>
          </button>
          <div className="kdna-library-metadata">
            {group.id === personalDocumentId && <span className="kdna-library-stage">{journeyUi.personalFoundation}</span>}
            {group.id === personalDocumentId && personalHidden && onRestorePersonal && <button type="button" className="kdna-library-text-button"
              data-testid="kdna-personal-restore" onClick={onRestorePersonal}>{journeyUi.restoreSidebar}</button>}
            <span className="kdna-library-stage" data-stage={group.current.stage}>{t(`kdnaLibrary.${group.current.stage}`)}</span>
            {group.current.example && <span>{t("kdnaLibrary.example")}</span>}
            {group.current.relation === "collected" && <span>{t("kdnaLibrary.collected")}</span>}
            <span>{t("kdnaLibrary.authorLabel", { author: group.current.author || t("kdnaLibrary.authorUnknown") })}</span>
            <span>{t("kdnaLibrary.issueCount", { count: group.current.issues.length })}</span>
            {group.current.stage !== "draft" && group.versions.some(version => version.stage === "draft") && <button type="button"
              className="kdna-library-text-button kdna-library-resume-draft" aria-label={t("kdnaLibrary.resumeNamedDraft", { title: group.current.title })}
              onClick={() => onOpen(group.versions.find(version => version.stage === "draft")!)}>{t("kdnaLibrary.resumeDraft")}</button>}
          </div>
          <details className="kdna-library-version-fold">
            <summary><Icon name="branch" size={14} /><span>{t("kdnaLibrary.version", { version: group.current.version })}</span>
              {group.versions.length > 1 && <span>· {t("kdnaLibrary.versions", { count: group.versions.length })}</span>}
              <span className="sr-only">{t("kdnaLibrary.versionDetails")}</span><Icon name="chevronDown" size={13} />
            </summary>
            <div className="kdna-library-version-rows">
              {group.versions.map(version => <div key={version.version} className="kdna-library-version-row">
                <div><strong>{t("kdnaLibrary.version", { version: version.version })}</strong><span>{version.updated}</span>
                  <p>{version.changes[0] || t("kdnaLibrary.noChanges")}</p></div>
                <button type="button" className="kdna-library-text-button" aria-label={t("kdnaLibrary.previewNamedVersion", { title: version.title, version: version.version })}
                  onClick={() => onOpen(version)}>{t("kdnaLibrary.previewVersion")}</button>
              </div>)}
            </div>
          </details>
        </div>
      </li>)}
    </ul> : !!groups.length && <div className="kdna-library-empty">
      <h2>{t("kdnaLibrary.noResults")}</h2>
      <p>{t("kdnaLibrary.noResultsDescription")}</p>
      <button type="button" className="kdna-library-button" onClick={clearFilters}>{t("kdnaLibrary.clearFilters")}</button>
    </div>}
    {pageCount > 1 && <nav className="kdna-library-pagination" aria-label={t("kdnaLibrary.page", { page: currentPage + 1, total: pageCount })}>
      <button type="button" className="kdna-library-text-button" disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>{t("kdnaLibrary.previous")}</button>
      <span>{t("kdnaLibrary.page", { page: currentPage + 1, total: pageCount })}</span>
      <button type="button" className="kdna-library-text-button" disabled={currentPage + 1 === pageCount} onClick={() => setPage(currentPage + 1)}>{t("kdnaLibrary.next")}</button>
    </nav>}
    <p className="kdna-library-notice">{t("kdnaLibrary.demoNote")}</p>
  </section>;
}

/** Reading and bounded selection of frontend content; no adoption, model or file API calls. */
export function KdnaReaderView({ document, documents, onRevise, selection, onSelectionChange, previewOnly, onSavePersonal }: {
  document: StudioDocument;
  documents: StudioDocument[];
  onRevise: (document: StudioDocument) => void;
  selection?: string[];
  onSelectionChange?: (selection: string[]) => void;
  previewOnly?: boolean;
  onSavePersonal?: (document: StudioDocument) => void;
}) {
  const { t, i18n } = useTranslation();
  const journeyUi = getJourneyUi(i18n.language);
  const instanceId = useId();
  const [tab, setTab] = useState<ReaderTab>("read");
  const [previewVersion, setPreviewVersion] = useState<string | null>(null);
  const [selectionOpen, setSelectionOpen] = useState(false);
  const [retained, setRetained] = useState<Selection>({});
  const [pending, setPending] = useState<Selection>({});
  const [pendingInvalid, setPendingInvalid] = useState(false);
  const [expandedSelections, setExpandedSelections] = useState<Record<string, boolean>>({});
  const [selectionMessage, setSelectionMessage] = useState("");
  const tabsRef = useRef<HTMLDivElement>(null);
  const useButtonRef = useRef<HTMLButtonElement>(null);
  const selectionHeadingRef = useRef<HTMLHeadingElement>(null);
  const allDocuments = useMemo(() => [document, ...documents.filter(item => item.id !== document.id || item.version !== document.version)], [document, documents]);
  const groups = useMemo(() => groupDocuments(allDocuments), [allDocuments]);
  const versions = groups.find(group => group.id === document.id)?.versions || [document];
  const reading = versions.find(version => version.version === previewVersion) || document;
  const resolveSelection = (selection: Selection) => Object.entries(selection).flatMap(([id, choice]) => {
    const selectedDocument = groups.find(group => group.id === id)?.versions.find(version => version.version === choice.version);
    return selectedDocument ? [{ document: selectedDocument, choice }] : [];
  });
  const selected = resolveSelection(pending);
  const externalSelection = useMemo(() => selection === undefined ? null : decodeSelection(selection), [selection]);
  const retainedSelection = externalSelection?.selection || retained;
  const retainedDocuments = resolveSelection(retainedSelection);
  const staleIssues = (items: ReturnType<typeof resolveSelection>) => items.some(({ document: item, choice }) =>
    !item.issues.length || (choice.issues !== null && choice.issues.some(id => !item.issues.some(issue => issue.id === id))));
  const retainedUnavailable = !!externalSelection?.invalid || retainedDocuments.length !== Object.keys(retainedSelection).length || staleIssues(retainedDocuments);
  const missingSelection = pendingInvalid || selected.length !== Object.keys(pending).length || staleIssues(selected);
  const emptyIssueSelection = selected.some(({ document: item, choice }) => !item.issues.length || (choice.issues !== null && !choice.issues.length));

  useEffect(() => {
    setTab("read"); setPreviewVersion(null); setSelectionOpen(false); setSelectionMessage("");
  }, [document.id, document.version]);
  useEffect(() => { if (selectionOpen) selectionHeadingRef.current?.focus(); }, [selectionOpen]);

  const changeTabWithKeyboard = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let next: number;
    if (event.key === "ArrowRight") next = (index + 1) % READER_TABS.length;
    else if (event.key === "ArrowLeft") next = (index + READER_TABS.length - 1) % READER_TABS.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = READER_TABS.length - 1;
    else return;
    event.preventDefault(); setTab(READER_TABS[next]);
    tabsRef.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next]?.focus();
  };
  const openSelection = () => {
    const next = copySelection(retainedSelection);
    if (!Object.keys(next).length && !externalSelection?.invalid && reading.issues.length) next[reading.id] = { version: reading.version, issues: null };
    setPending(next); setPendingInvalid(!!externalSelection?.invalid); setExpandedSelections({}); setSelectionOpen(true); setSelectionMessage("");
  };
  const closeSelection = () => {
    setSelectionOpen(false);
    requestAnimationFrame(() => useButtonRef.current?.focus());
  };
  const toggleDocument = (group: DocumentGroup, checked: boolean) => {
    setPending(previous => {
      const next = copySelection(previous);
      if (checked) {
        const selectable = group.id === reading.id && reading.issues.length ? reading : group.versions.find(version => version.issues.length);
        if (selectable) next[group.id] = { version: selectable.version, issues: null };
      } else delete next[group.id];
      return next;
    });
  };
  const toggleIssue = (item: StudioDocument, issueId: string, checked: boolean) => {
    setPending(previous => {
      const selection = previous[item.id];
      if (!selection) return previous;
      const ids = selection.issues === null ? item.issues.map(issue => issue.id)
        : selection.issues.filter(id => item.issues.some(issue => issue.id === id));
      const nextIds = checked ? [...new Set([...ids, issueId])] : ids.filter(id => id !== issueId);
      return { ...previous, [item.id]: { version: item.version, issues: item.issues.every(issue => nextIds.includes(issue.id)) ? null : nextIds } };
    });
  };
  const keepSelection = () => {
    if (missingSelection || emptyIssueSelection) return;
    const next = copySelection(pending);
    const encoded = selected.flatMap(({ document: item, choice }) => choice.issues === null
      ? [`${item.id}@${item.version}`]
      : choice.issues.map(id => `${item.id}@${item.version}#${id}`));
    setRetained(next); onSelectionChange?.(encoded);
    setSelectionMessage(encoded.length ? "" : "kdnaLibrary.selectionCleared"); closeSelection();
  };
  const clearRetained = () => {
    setRetained({}); onSelectionChange?.([]); setSelectionMessage("kdnaLibrary.selectionCleared");
    requestAnimationFrame(() => useButtonRef.current?.focus());
  };
  const readVersion = (version: string | null) => {
    setPreviewVersion(version); setTab("read");
    requestAnimationFrame(() => tabsRef.current?.querySelector<HTMLButtonElement>('[role="tab"]')?.focus());
  };

  return <section className="kdna-library-reader" data-testid="kdna-reader-view" data-document-id={reading.id} data-version={reading.version}>
    <div className="kdna-library-reader-intro">
      <div className="kdna-library-metadata"><span>{t("kdnaLibrary.authorLabel", { author: reading.author || t("kdnaLibrary.authorUnknown") })}</span>
        {reading.example && <span>{t("kdnaLibrary.example")}</span>}
        <span>{t("kdnaLibrary.version", { version: reading.version })}</span>
        {reading.stage === "draft" && <span className="kdna-library-stage" data-stage="draft">{t("kdnaLibrary.draft")}</span>}</div>
      <p className="kdna-library-reader-summary">{reading.summary}</p>
      <div className="kdna-library-reader-actions">
        <button type="button" className="kdna-library-button" onClick={() => onRevise(reading)}><Icon name="chat" size={16} />{t(reading.relation === "collected" ? "kdnaLibrary.derive" : "kdnaLibrary.revise")}</button>
        {!previewOnly && <button ref={useButtonRef} type="button" className="kdna-library-button" data-testid="kdna-library-use"
          aria-expanded={selectionOpen} aria-controls={`${instanceId}-selection`} onClick={() => selectionOpen ? closeSelection() : openSelection()}><Icon name="plus" size={16} />{t("kdnaLibrary.use")}</button>}
        {onSavePersonal && reading.issues.length > 0 && (
          <button type="button" className="kdna-library-button" onClick={() => onSavePersonal(reading)}>
            {reading.personalSave ? journeyUi.revisePersonal : journeyUi.savePersonal}
          </button>
        )}
      </div>
      {reading.relation === "collected" && <p className="kdna-library-derivation-note">{t("kdnaLibrary.deriveNote")}</p>}
      <p className="kdna-library-reader-notice">{previewOnly ? journeyUi.previewBadge : t("kdnaLibrary.readerDemoNote")}</p>
      {(!!retainedDocuments.length || retainedUnavailable) && <div className="kdna-library-retained" role="status">
        <div><strong>{t("kdnaLibrary.retained", { count: retainedDocuments.length })}</strong><span>{t(retainedUnavailable ? "kdnaLibrary.selectionUnavailable" : "kdnaLibrary.retainedNote")}</span></div>
        <button type="button" className="kdna-library-text-button" onClick={clearRetained}>{t("kdnaLibrary.clearSelection")}</button>
      </div>}
      {selectionMessage && <p className="kdna-library-selection-message" role="status">{t(selectionMessage)}</p>}
      {reading.version !== document.version && <div className="kdna-library-version-preview"><span>{t("kdnaLibrary.readingVersion")} · {reading.title !== document.title && `${reading.title} · `}{t("kdnaLibrary.version", { version: reading.version })}</span>
        <button type="button" className="kdna-library-text-button" onClick={() => readVersion(null)}>{t("kdnaLibrary.returnVersion", { version: document.version })}</button></div>}
    </div>
    <div className={`kdna-library-reader-layout${selectionOpen ? " kdna-library-has-selection" : ""}`}>
      <div className="kdna-library-reading-column">
        <div ref={tabsRef} role="tablist" aria-label={t("kdnaLibrary.readerTabs")} className="kdna-library-tabs">
          {READER_TABS.map((value, index) => <button key={value} type="button" role="tab" id={`${instanceId}-tab-${value}`}
            tabIndex={tab === value ? 0 : -1} aria-selected={tab === value} aria-controls={`${instanceId}-panel`}
            onClick={() => setTab(value)} onKeyDown={event => changeTabWithKeyboard(event, index)}>{t(`kdnaLibrary.${value}`)}</button>)}
        </div>
        <div id={`${instanceId}-panel`} role="tabpanel" aria-labelledby={`${instanceId}-tab-${tab}`} tabIndex={0} className="kdna-library-tab-content">
          {tab === "read" && <div className="kdna-library-reading">
            {reading.issues.length ? reading.issues.map((issue, index) => <article className="kdna-library-issue" key={issue.id} data-testid="kdna-library-issue">
              <div className="kdna-library-issue-number" aria-hidden="true">{String(index + 1).padStart(2, "0")}</div>
              <div className="kdna-library-issue-content"><h2>{issue.question}</h2><p className="kdna-library-issue-label">{t("kdnaLibrary.viewLabel")}</p><div className="kdna-library-judgment">{paragraphs(issue.judgment)}</div>
                {(issue.why.trim() || issue.conditions.trim()) && <div className="kdna-library-issue-context">{issue.why.trim() && <><h3>{t("kdnaLibrary.why")}</h3>{paragraphs(issue.why)}</>}
                  {issue.conditions.trim() && <><h3>{t("kdnaLibrary.conditions")}</h3>{paragraphs(issue.conditions)}</>}</div>}
                <details className="kdna-library-issue-source"><summary><Icon name="quote" size={14} />{t("kdnaLibrary.issueSource")}<Icon name="chevronDown" size={13} /></summary><p>{issue.source || t("kdnaLibrary.sourceMissing")}</p></details>
              </div>
            </article>) : <div className="kdna-library-empty kdna-library-empty-compact"><LineIllustration name="judgment-reading" className="kdna-library-empty-illustration" />
              <h2>{t("kdnaLibrary.noIssuesTitle")}</h2><p>{t("kdnaLibrary.noIssuesDescription")}</p>
              <button type="button" className="kdna-library-button" onClick={() => onRevise(reading)}>{t(reading.relation === "collected" ? "kdnaLibrary.derive" : "kdnaLibrary.revise")}</button></div>}
          </div>}
          {tab === "sources" && <div className="kdna-library-sources">
            <h2>{t("kdnaLibrary.sourceTitle")}</h2><p className="kdna-library-section-note">{t("kdnaLibrary.sourceNote")}</p>
            <dl className="kdna-library-source-author"><div><dt>{t("kdnaLibrary.author")}</dt><dd>{reading.author || t("kdnaLibrary.authorUnknown")}</dd></div>
              <div><dt>{t("kdnaLibrary.domainLabel")}</dt><dd>{reading.domains?.join(" · ") || reading.domain}</dd></div></dl>
            <div className="kdna-library-source-prose">{paragraphs(reading.source || t("kdnaLibrary.sourceMissing"))}</div>
            {!!reading.issues.length && <><h3 className="kdna-library-section-label">{t("kdnaLibrary.sourceDetails")}</h3>
              <ol className="kdna-library-source-list">{reading.issues.map(issue => <li key={issue.id}><strong>{issue.question}</strong><p>{issue.source || t("kdnaLibrary.sourceMissing")}</p></li>)}</ol></>}
          </div>}
          {tab === "history" && <div className="kdna-library-history">
            <h2>{t("kdnaLibrary.historyTitle")}</h2><p className="kdna-library-section-note">{t("kdnaLibrary.historyNote")}</p>
            <ol className="kdna-library-history-list">{versions.map(version => <li key={version.version} data-current={version.version === reading.version}>
              <div className="kdna-library-history-heading"><strong>{t("kdnaLibrary.version", { version: version.version })}</strong>
                {version.version === reading.version ? <span>{t("kdnaLibrary.readingVersion")}</span>
                  : <button type="button" className="kdna-library-text-button" aria-label={t("kdnaLibrary.previewNamedVersion", { title: version.title, version: version.version })}
                    onClick={() => readVersion(version.version)}>{t("kdnaLibrary.previewVersion")}</button>}</div>
              <p className="kdna-library-history-date">{t("kdnaLibrary.updated", { date: version.updated })}</p>
              <ul>{version.changes.length ? version.changes.map((change, index) => <li key={index}>{change}</li>) : <li>{t("kdnaLibrary.noChanges")}</li>}</ul>
            </li>)}</ol>
            {versions.length === 1 && <p className="kdna-library-history-end">{t("kdnaLibrary.noOlderVersions")}</p>}
          </div>}
        </div>
      </div>
      {selectionOpen && <section id={`${instanceId}-selection`} className="kdna-library-selection" data-testid="kdna-library-selection"
        aria-labelledby={`${instanceId}-selection-title`} onKeyDown={event => { if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); closeSelection(); } }}>
        <div className="kdna-library-selection-heading"><h2 ref={selectionHeadingRef} tabIndex={-1} id={`${instanceId}-selection-title`}>{t("kdnaLibrary.selectionTitle")}</h2>
          <button type="button" className="kdna-library-icon-button" aria-label={t("kdnaLibrary.closeSelection")} onClick={closeSelection}><Icon name="x" size={17} /></button></div>
        <p className="kdna-library-selection-intro">{t("kdnaLibrary.selectionIntro")}</p>
        <div className="kdna-library-selection-documents">
          {groups.map(group => {
            const choice = pending[group.id];
            const selectedVersion = choice ? group.versions.find(version => version.version === choice.version) : group.current;
            const describedVersion = selectedVersion || group.current;
            const canSelect = group.versions.some(version => version.issues.length);
            const checkedIssueIds = choice?.issues === null ? selectedVersion?.issues.map(issue => issue.id) || [] : choice?.issues || [];
            const choiceNeedsAttention = !!choice && (!selectedVersion || !selectedVersion.issues.length || choice.issues?.length === 0
              || (choice.issues !== null && choice.issues.some(id => !selectedVersion.issues.some(issue => issue.id === id))));
            return <div className="kdna-library-selection-document" key={group.id} data-selected={!!choice}>
              <label className="kdna-library-selection-check"><input type="checkbox" value={group.id} data-testid="kdna-library-select-document"
                checked={!!choice} disabled={!canSelect && !choice} onChange={event => toggleDocument(group, event.target.checked)}
                aria-label={t("kdnaLibrary.selectionDocument", { title: describedVersion.title })} />
                <span><strong>{describedVersion.title}</strong><small>{t("kdnaLibrary.authorLabel", { author: describedVersion.author || t("kdnaLibrary.authorUnknown") })}{describedVersion.example && <> · {t("kdnaLibrary.example")}</>}</small></span></label>
              {!canSelect && <p className="kdna-library-selection-help">{t("kdnaLibrary.noSelectableIssues")}</p>}
              {!!choice && <details className="kdna-library-selection-options" open={!!expandedSelections[group.id] || choiceNeedsAttention}
                onToggle={event => { const open = event.currentTarget.open; setExpandedSelections(previous => previous[group.id] === open ? previous : { ...previous, [group.id]: open }); }}>
                <summary aria-label={t("kdnaLibrary.adjustSelection", { title: describedVersion.title })}>
                  <span>{t("kdnaLibrary.version", { version: choice.version })} · {choice.issues === null ? t("kdnaLibrary.fullDocument") : t("kdnaLibrary.selectedIssues", { count: checkedIssueIds.length })}</span>
                  <span>{t("kdnaLibrary.adjust")}<Icon name="chevronDown" size={13}/></span>
                </summary>
                {(group.versions.length > 1 || !selectedVersion) && <label className="kdna-library-version-select"><span>{t("kdnaLibrary.versionLabel")}</span>
                  <select value={choice.version} data-testid="kdna-library-select-version" aria-label={t("kdnaLibrary.selectionVersion", { title: group.current.title })}
                    onChange={event => setPending(previous => ({ ...previous, [group.id]: { version: event.target.value, issues: null } }))}>
                    {!selectedVersion && <option value={choice.version} disabled>{t("kdnaLibrary.unavailableVersion", { version: choice.version })}</option>}
                    {group.versions.map(version => <option key={version.version} value={version.version} disabled={!version.issues.length}>{version.version} · {t(`kdnaLibrary.${version.stage}`)}</option>)}
                  </select></label>}
                {group.versions.length > 1 && <p className="kdna-library-selection-help">{t("kdnaLibrary.versionChangeNote")}</p>}
                {selectedVersion && <fieldset className="kdna-library-selection-issues"><legend>{t("kdnaLibrary.chooseIssues")}</legend>
                  <p className="kdna-library-selection-help">{t("kdnaLibrary.selectionConditions")}</p>
                  {selectedVersion.issues.map(issue => <label key={issue.id} className="kdna-library-issue-check"><input type="checkbox" value={issue.id}
                    data-testid="kdna-library-select-issue" checked={checkedIssueIds.includes(issue.id)} onChange={event => toggleIssue(selectedVersion, issue.id, event.target.checked)} />
                    <span>{issue.question}<small>{issue.conditions}</small></span></label>)}
                </fieldset>}
              </details>}
              {!!choice && !selectedVersion && <p className="kdna-library-selection-error" role="alert">{t("kdnaLibrary.unavailableVersionHelp")}</p>}
              {choice?.issues?.length === 0 && <p className="kdna-library-selection-error" role="alert">{t("kdnaLibrary.emptyIssueSelection")}</p>}
            </div>;
          })}
        </div>
        <div className="kdna-library-selection-summary"><span>{t("kdnaLibrary.selected", { count: selected.length })}</span>
          {!selected.length && <p>{t("kdnaLibrary.selectionEmpty")}</p>}
          {missingSelection && <p className="kdna-library-selection-error" role="alert">{t("kdnaLibrary.selectionUnavailable")}</p>}
          {(!!Object.keys(pending).length || pendingInvalid) && <button type="button" className="kdna-library-text-button" onClick={() => { setPending({}); setPendingInvalid(false); selectionHeadingRef.current?.focus(); }}>{t("kdnaLibrary.clearSelection")}</button>}
        </div>
        <p className="kdna-library-selection-boundary">{t("kdnaLibrary.selectionBoundary")}</p>
        <div className="kdna-library-selection-footer"><button type="button" className="kdna-library-button" onClick={closeSelection}>{t("kdnaLibrary.cancelSelection")}</button>
          <button type="button" className="kdna-library-button kdna-library-button-primary" data-testid="kdna-library-selection-keep" disabled={missingSelection || emptyIssueSelection} onClick={keepSelection}>{t("kdnaLibrary.keepSelection")}</button></div>
      </section>}
    </div>
  </section>;
}
