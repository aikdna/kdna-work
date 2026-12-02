import { useEffect, useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { getKdnaAssets, getKdnaStatus, libraryAssets } from "../api";
import { PageBack, PageTitle, PageRefresh } from "./PageShell";
import { AsyncNote } from "./AsyncState";
import { Icon } from "./Icon";
import { KdnaAssetOverview } from "./KdnaAssetOverview";
import "./KdnaSpace.css";

export type KdnaWorkspaceRequest = { key: number; path?: string; view?: "create" | "manage" };
type Access = "unknown" | "public" | "password" | "account" | "key";
type Asset = { id: string; name: string; path?: string; relative?: string; summary?: string; domain: string; version?: string; origin: "file" | "catalog" | "remote"; access: Access; demo?: boolean };
const DOMAINS = ["communication", "creation", "design", "research", "engineering"] as const;
const ACCESS: Access[] = ["public", "password", "account", "key"];

function relativeFileLocation(asset: Asset, workspace: string) {
  const path = asset.path || "";
  const directory = workspace.replace(/[\\/]+$/, "");
  const prefix = workspace && [`${directory}/`, `${directory}\\`].find(value => path.startsWith(value));
  return prefix ? path.slice(prefix.length) : asset.relative || path;
}

// Presentation-only examples are opt-in and never enter the real catalog or Recent list.
function examples(t: (key: string) => string): Asset[] {
  return [
    { id: "communication", domain: "communication", access: "public", origin: "file" },
    { id: "editorial", domain: "creation", access: "password", origin: "file" },
    { id: "brand", domain: "design", access: "account", origin: "remote" },
    { id: "research", domain: "research", access: "public", origin: "remote" },
    { id: "engineering", domain: "engineering", access: "key", origin: "remote" },
  ].map(a => ({ ...a, name: t(`kdnaSpace.examples.${a.id}.title`), summary: t(`kdnaSpace.examples.${a.id}.summary`), version: "1.0.0", demo: true })) as Asset[];
}

export function KdnaFileCollection({ active, assetRequest, openLibraryKey = 0, onAssetOpened, onViewChange, onExit, backLabel }: {
  onExit: () => void; backLabel?: string;
  onViewChange?: (view: string) => void;
  active: boolean; assetRequest?: KdnaWorkspaceRequest; openLibraryKey?: number;
  onAssetOpened?: (asset: { path: string; name: string }) => void;
}) {
  const { t } = useTranslation();
  const [view, setView] = useState<"manage" | "detail">("manage");
  const [assets, setAssets] = useState<Asset[]>([]);
  const [loading, setLoading] = useState(true);
  const [errors, setErrors] = useState<string[]>([]);
  const [refresh, setRefresh] = useState(0);
  const [workspace, setWorkspace] = useState("");
  useEffect(() => { onViewChange?.(view); }, [view, onViewChange]);
  const [selected, setSelected] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [location, setLocation] = useState("all");
  const [domain, setDomain] = useState("all");
  const [access, setAccess] = useState("all");
  const [demo, setDemo] = useState(false);
  const [page, setPage] = useState(0);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const filtersId = useId();

  useEffect(() => {
    if (!active) return;
    let current = true;
    setLoading(true); setErrors([]);
    Promise.allSettled([getKdnaAssets(), libraryAssets(), getKdnaStatus()]).then(([files, catalog, status]) => {
      if (!current) return;
      const entries: Asset[] = []; const failed: string[] = [];
      if (files.status === "fulfilled") entries.push(...files.value.map(a => ({ id: a.path, path: a.path, relative: a.relative, name: a.name.replace(/\.kdna$/i, ""), domain: "unclassified", origin: "file" as const, access: "unknown" as const })));
      else failed.push("files");
      if (catalog.status === "fulfilled" && catalog.value.ok && Array.isArray(catalog.value.assets)) {
        // Protected personal judgments live in the owner-only personal section;
        // they must never leak into this generic file collection.
        entries.push(...catalog.value.assets
          .filter(a => !a.protected && !a.requires_decryption)
          .map(a => ({ id: `catalog:${a.asset_id}:${a.version}`, name: a.title || a.asset_id, summary: a.summary, domain: a.domain || "unclassified", version: a.version, origin: "catalog" as const, access: "unknown" as const })));
      } else failed.push("catalog");
      setAssets(entries); setErrors(failed); setLoading(false);
      setWorkspace(status.status === "fulfilled" ? status.value.workspace || "" : "");
    });
    return () => { current = false; };
  }, [active, refresh]);

  useEffect(() => {
    if (!assetRequest?.key) return;
    setDemo(false);
    if (assetRequest.view) setView("manage");
    else if (assetRequest.path) { setSelected(assetRequest.path); setView("detail"); }
    else setView("manage");
  }, [assetRequest]);
  useEffect(() => { if (openLibraryKey) setView("manage"); }, [openLibraryKey]);
  useEffect(() => { setPage(0); }, [query, domain, access, location, demo]);

  const rows = demo ? examples(t) : assets;
  const duplicateFileNames = useMemo(() => {
    const pathsByName = new Map<string, Set<string>>();
    for (const item of rows) {
      if (!item.path) continue;
      const paths = pathsByName.get(item.name) || new Set<string>();
      paths.add(item.path); pathsByName.set(item.name, paths);
    }
    return new Set([...pathsByName].filter(([, paths]) => paths.size > 1).map(([name]) => name));
  }, [rows]);
  const domains = Array.from(new Set([...DOMAINS, ...rows.map(a => a.domain)]));
  const labelDomain = (value: string) => t(`kdnaSpace.domains.${value}`, { defaultValue: value });
  const filtered = rows.filter(a =>
    (location === "all" || (location === "remote" ? a.origin === "remote" : a.origin !== "remote")) &&
    (domain === "all" || a.domain === domain) && (access === "all" || a.access === access) &&
    `${a.name} ${a.summary || ""} ${a.path || ""}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  const pageCount = Math.max(1, Math.ceil(filtered.length / 30));
  const currentPage = Math.min(page, pageCount - 1);
  const visibleRows = filtered.slice(currentPage * 30, currentPage * 30 + 30);
  const filterCount = [domain, access, location].filter(value => value !== "all").length;
  const hasSearch = !!query.trim();
  const hasCriteria = query.length > 0 || filterCount > 0;
  const isEmptyCollection = !demo && assets.length === 0 && !hasSearch && filterCount === 0;
  const asset = useMemo(() => rows.find(a => a.id === selected), [rows, selected]);
  const open = (a: Asset) => {
    setSelected(a.id); setView("detail");
    if (!a.demo) onAssetOpened?.({path: a.id, name: a.name});
  };
  const resetFilters = () => { setQuery(""); setDomain("all"); setAccess("all"); setLocation("all"); };
  const accessInfo = asset && <div className="kdna-file-access-info"><strong>{t(`kdnaSpace.permissions.${asset.access}.title`)}</strong><p>{t(`kdnaSpace.permissions.${asset.access}.hint`)}</p></div>;

  return <div className="kdna-space kdna-file-collection" data-testid="kdna-file-collection">
    {active && <PageBack label={view === "detail" ? t("kdnaSpace.backManage") : backLabel || t("kdnaStudio.backLibrary")} onClick={() => view === "detail" ? setView("manage") : onExit()} />}

    {view === "manage" && <section data-testid="kdna-manager" className="kdna-file-manager">
      {active && <><PageTitle>{t("kdnaSpace.filesTitle")}</PageTitle><PageRefresh label={t("kdnaSpace.refresh")} onClick={() => setRefresh(n => n + 1)} disabled={loading}/></>}
      <p className="kdna-file-intro">{t("kdnaSpace.manageHint")}</p>
      {(rows.length > 0 || hasCriteria) && <>
        <div className="kdna-file-toolbar">
          <label className="kdna-file-search"><Icon name="search" size={16}/><input type="search" value={query} onChange={e => setQuery(e.target.value)} placeholder={t("kdnaSpace.search")} aria-label={t("kdnaSpace.search")}/></label>
          <button type="button" className="kdna-file-filter-toggle" aria-expanded={filtersOpen} aria-controls={filtersId} onClick={() => setFiltersOpen(value => !value)}>{t("kdnaSpace.filters")}{filterCount > 0 && <span>{t("kdnaSpace.filterCount", { count: filterCount })}</span>}<Icon name="chevronRight" size={15}/></button>
          {hasCriteria && <button type="button" className="kdna-file-text-button" onClick={resetFilters}>{t("kdnaSpace.resetFilters")}</button>}
        </div>
        <div id={filtersId} hidden={!filtersOpen} className="kdna-file-filter-fields">
          <div className="kdna-file-filter-selects">
            <label><span>{t("kdnaSpace.domain")}</span><select value={domain} onChange={e => setDomain(e.target.value)} aria-label={t("kdnaSpace.domain")}><option value="all">{t("kdnaSpace.allDomains")}</option>{domains.map(d => <option key={d} value={d}>{labelDomain(d)}</option>)}</select></label>
            <label><span>{t("kdnaSpace.access")}</span><select value={access} onChange={e => setAccess(e.target.value)} aria-label={t("kdnaSpace.access")}><option value="all">{t("kdnaSpace.allAccess")}</option>{[...ACCESS, "unknown" as const].map(a => <option key={a} value={a}>{t(`kdnaSpace.permissions.${a}.title`)}</option>)}</select></label>
          </div>
          <div className="kdna-file-location-filter" role="group" aria-label={t("kdnaSpace.location")}>
            {(["all", "local", "remote"] as const).map(value => <button type="button" key={value} aria-pressed={location === value} onClick={() => setLocation(value)}>{t(`kdnaSpace.locations.${value}`)}{value === "remote" && !demo && <span>{t("kdnaSpace.planned")}</span>}</button>)}
          </div>
          <details className="kdna-file-access-help"><summary>{t("kdnaSpace.permissionsHelp")}</summary><div>{ACCESS.map(a => <div key={a}><strong>{t(`kdnaSpace.permissions.${a}.title`)}</strong><p>{t(`kdnaSpace.permissions.${a}.hint`)}</p></div>)}</div><p>{t("kdnaSpace.permissionBoundary")}</p></details>
        </div>
      </>}
      {demo && <div className="kdna-design-notice" role="status" data-testid="kdna-design-notice"><Icon name="image" size={16} /><span>{t("kdnaSpace.exampleNotice")}</span></div>}
      {!demo && errors.length > 0 && <AsyncNote kind="error" text={t("kdnaSpace.readError", { sources: errors.map(e => t(`kdnaSpace.sources.${e}`)).join("、") })} onRetry={() => setRefresh(n => n + 1)} testId="kdna-collection-error" />}
      {!demo && loading ? <AsyncNote kind="loading" /> : visibleRows.length > 0 ? <ul className="kdna-file-list">
        {visibleRows.map(a => <li key={a.id} data-testid="kdna-asset-row"><button type="button" onClick={() => open(a)}><Icon name="diamond" size={19}/><span><strong>{a.name}</strong><span>{a.path && duplicateFileNames.has(a.name) ? relativeFileLocation(a, workspace) : a.summary || t(a.path ? "kdnaSpace.fileOpenInfo" : "kdnaSpace.noSummary")}</span></span><Icon name="chevronRight" size={16}/></button></li>)}
      </ul> : !(errors.length && !demo) && <div className="kdna-file-empty" data-testid="kdna-manager-empty"><Icon name={location === "remote" ? "shield" : "folder"} size={30}/><h2>{t(isEmptyCollection ? "kdnaSpace.noFiles" : location === "remote" && !demo ? "kdnaSpace.remoteTitle" : "kdnaSpace.noResults")}</h2><p>{t(isEmptyCollection ? "kdnaSpace.noFilesHint" : location === "remote" && !demo ? "kdnaSpace.remoteHint" : "kdnaSpace.noResultsHint")}</p></div>}
      {pageCount > 1 && <div className="kdna-manager-pagination"><button type="button" disabled={!currentPage} onClick={() => setPage(currentPage - 1)}>{t("kdnaSpace.previous")}</button><span>{currentPage + 1} / {pageCount}</span><button type="button" disabled={currentPage + 1 === pageCount} onClick={() => setPage(currentPage + 1)}>{t("kdnaSpace.next")}</button></div>}
      <div className="kdna-file-secondary">
        {!demo && <details className="kdna-file-folder"><summary>{t("kdnaSpace.currentFolder")}</summary><p>{workspace || t("kdnaSpace.folderUnavailable")}</p><p>{t("kdnaSpace.scope")}</p></details>}
        <button type="button" className="kdna-file-text-button" onClick={() => { setDemo(value => !value); resetFilters(); setFiltersOpen(false); }} data-testid="kdna-toggle-examples">{t(demo ? "kdnaSpace.exitExamples" : "kdnaSpace.viewExamples")}</button>
      </div>
    </section>}

    {view === "detail" && <section className="kdna-file-detail" data-testid="kdna-detail">
      {active && <PageTitle>{asset?.name || t("kdnaSpace.filesTitle")}</PageTitle>}
      {asset ? <>
        {asset.demo && <p className="kdna-design-notice">{t("kdnaSpace.exampleNotice")}</p>}
        {asset.path && !asset.demo ? <KdnaAssetOverview asset={asset.path} name={asset.name} showTitle={false}>{accessInfo}</KdnaAssetOverview> : <section className="kdna-file-overview"><h2>{t("kdnaSpace.filePurpose")}</h2><p className="kdna-file-purpose">{asset.summary || t("kdnaSpace.fileNoSummary")}</p><details className="kdna-file-information"><summary>{t("kdnaSpace.fileInformation")}</summary><dl><div><dt>{t("kdnaSpace.domain")}</dt><dd>{labelDomain(asset.domain)}</dd></div><div><dt>{t("kdnaSpace.version")}</dt><dd>{asset.version || t("workbench.notRecorded")}</dd></div><div><dt>{t("workbench.source")}</dt><dd>{t(`kdnaSpace.origins.${asset.origin}`)}</dd></div></dl>{accessInfo}</details></section>}
        <p className="kdna-file-read-note">{t("kdnaSpace.detailReadOnly")}</p>
      </> : loading ? <AsyncNote kind="loading" /> : <AsyncNote kind="error" text={t("workbench.missingAsset")} onRetry={() => setRefresh(n => n + 1)} />}
    </section>}
  </div>;
}
