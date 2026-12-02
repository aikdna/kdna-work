import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { PageShell, PageTitle } from "./PageShell";
import { AsyncBlock, AsyncNote, type AsyncState } from "./AsyncState";
import {
  getMcpServers,
  libraryAssets,
  libraryFacets,
  libraryToClean,
  packsList,
  type LibraryAssetEntry,
  type McpServer,
  type PackSummary,
} from "../api";
import { ROW_CARD } from "./kdna-ui";

// Design-token discipline (#3): every size/spacing below rides the M1 token
// utilities (text-body/text-caption, t1..t12, rounded-tok*, duration-fast +
// ease-tok). No raw px — designTokens.test.ts ratchets this file.
// Async states ride the shared three-piece set (AsyncState.tsx) — a failed
// fetch renders an honest error with retry, never a fake "nothing here".

const FACET_TABS = ["domain", "time", "frequency", "source", "soul"] as const;
type FacetTab = (typeof FACET_TABS)[number];

// Protected personal judgments are owner-only. They have their own section in
// the KDNA library and must never appear in public packs, facets or cleanup.
const publicAsset = (a: LibraryAssetEntry) => !a.protected && !a.requires_decryption;

type Async<T> = { state: AsyncState; data: T };
const pending = <T,>(): Async<T> => ({ state: "loading", data: undefined as T });

// Section header: title + live count + optional sub. The count chip is the
// at-a-glance answer to "how much is here"; hierarchy comes from tier + weight.
function SectionHead({
  title,
  count,
  sub,
}: {
  title: string;
  count?: number | null;
  sub?: string;
}) {
  return (
    <div className="mb-t3">
      <div className="flex items-baseline gap-t2">
        <h3 className="text-body font-semibold">{title}</h3>
        {count != null && <span className="text-caption text-faint font-mono">{count}</span>}
      </div>
      {sub && <p className="text-caption text-muted mt-t1">{sub}</p>}
    </div>
  );
}

// Read-only judgment-pack + library browser. Information architecture:
//   1. page head — what this surface is + live totals;
//   2. official packs — the catalog, as a scannable two-column card grid;
//   3. your library — installed/local assets, browsed through the facet tabs,
//      with the idle one-shot cleanup list folded underneath;
//   4. tool shelf — the MCP servers those judgments can call, compact rows.
// One fetch on entry / one fetch per facet tab click (no polling).
// Shell-free body: the KDNA home embeds it as its "library" sub-view (owner
// calibration 2026-08-07: the library lives UNDER the KDNA home, not as a
// parallel surface), while the standalone PacksView keeps the page chrome.
export function PacksContent({ onOpenPack, compact = false }: { onOpenPack: (name: string) => void; compact?: boolean }) {
  const { t } = useTranslation();
  const [packs, setPacks] = useState<Async<PackSummary[]>>(pending());
  const [assets, setAssets] = useState<Async<LibraryAssetEntry[]>>(pending());

  const loadPacks = useCallback(() => {
    setPacks(pending());
    packsList()
      .then((r) => { if (!r.ok || !Array.isArray(r.packs)) throw new Error("invalid packs response"); setPacks({ state: r.packs.length ? "ready" : "empty", data: r.packs }); })
      .catch(() => setPacks({ state: "error", data: [] }));
  }, []);
  const loadAssets = useCallback(() => {
    setAssets(pending());
    libraryAssets()
      .then((r) => { if (!r.ok || !Array.isArray(r.assets)) throw new Error("invalid library response"); setAssets({ state: "ready", data: r.assets.filter(publicAsset) }); })
      .catch(() => setAssets({ state: "error", data: [] }));
  }, []);

  useEffect(() => {
    loadPacks();
    loadAssets();
  }, [loadPacks, loadAssets]);

  return (
    <>
      <header className="flex items-end justify-between gap-t3 mb-t6">
        <div>
          <PageTitle>{t("workbench.catalog")}</PageTitle>
          <p className="text-caption text-muted mt-t1">{t("packs.sub")}</p>
        </div>
        {packs.state !== "loading" && assets.state !== "loading" && (
          <div className="text-caption text-faint font-mono shrink-0 pb-t1">
            {t("packs.statPacks", { count: String((packs.data ?? []).length) })}
            {" · "}
            {t("packs.statAssets", { count: String((assets.data ?? []).length) })}
          </div>
        )}
      </header>

      {compact && <section className="mb-t8" data-testid="kdna-library-assets">
        <SectionHead title={t("packs.libraryTitle")} count={assets.state === "ready" ? assets.data.length : null} sub={t("workbench.libraryHint")} />
        <AsyncBlock state={assets.state === "ready" && !assets.data.length ? "empty" : assets.state} emptyText={t("packs.libraryEmpty")} onRetry={loadAssets} testId="kdna-library-assets">
          <div className="space-y-t3">{(assets.data ?? []).map(a => <article key={a.asset_id} className="rounded-tokmd border border-line bg-panel p-t4">
            <div className="flex items-baseline justify-between gap-t3"><h3 className="text-body font-semibold">{a.title || a.asset_id}</h3><span className="text-caption text-muted">{a.version}</span></div>
            <p className="text-body text-muted mt-t2">{a.summary || t("workbench.noSummary")}</p>
            <p className="text-caption text-muted mt-t3">{t("workbench.source")}: {a.source || t("workbench.notRecorded")} · {t("workbench.saved")}</p>
          </article>)}</div>
        </AsyncBlock>
      </section>}
      <section data-testid="packs-official">
        <SectionHead
          title={t("packs.officialTitle")}
          count={packs.state === "ready" || packs.state === "empty" ? (packs.data ?? []).length : null}
          sub={t("packs.officialSub")}
        />
        <AsyncBlock
          state={packs.state}
          loadingText={t("packs.loading")}
          emptyText={t("packs.officialEmpty")}
          onRetry={loadPacks}
          testId="packs-official"
        >
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-t3" data-testid="packs-official-list">
            {(packs.data ?? []).map((p) => (
              <button
                key={p.name}
                data-testid={`pack-row-${p.name}`}
                onClick={() => onOpenPack(p.name)}
                className="rounded-tokmd border border-line bg-panel p-t4 text-left hover:border-lineStrong transition-colors duration-fast ease-tok flex flex-col gap-t2"
              >
                <span className="flex items-start justify-between gap-t2">
                  <span className="w-t9 h-t9 rounded-tokmd bg-accentSoft text-accent grid place-items-center text-body shrink-0">
                    ✦
                  </span>
                  <span className="text-caption text-faint font-mono">
                    {t("packs.version")} {p.version}
                  </span>
                </span>
                <span className="text-body font-semibold block">
                  {p.vertical} · {p.name}
                </span>
                <span className="text-caption text-muted line-clamp-2">{p.description}</span>
              </button>
            ))}
          </div>
        </AsyncBlock>
      </section>

      {compact ? <details className="mt-t8"><summary className="text-caption text-muted cursor-pointer">{t("workbench.libraryAdvanced")}</summary><LibrarySection assets={assets} onRetryAssets={loadAssets} /></details> : <LibrarySection assets={assets} onRetryAssets={loadAssets} />}

      <details className="mt-t8"><summary className="text-caption text-muted cursor-pointer">{t("workbench.advanced")}</summary><ToolShelf /></details>
    </>
  );
}

export function PacksView({ onOpenPack }: { onOpenPack: (name: string) => void }) {
  return (
    <PageShell width="max-w-3xl" testId="packs-view">
      <PacksContent onOpenPack={onOpenPack} />
    </PageShell>
  );
}

// Your library: installed + locally-created assets, browsed through the five
// facet tabs (the archive is the browsing mechanism, not a separate section).
// The idle one-shot cleanup list folds underneath as a quiet sub-block.
function LibrarySection({
  assets,
  onRetryAssets,
}: {
  assets: Async<LibraryAssetEntry[]>;
  onRetryAssets: () => void;
}) {
  const { t } = useTranslation();
  const [tab, setTab] = useState<FacetTab>("domain");
  const [facets, setFacets] = useState<Async<{ ok: boolean; facet?: string; facet_data?: unknown }>>(pending());
  const [toClean, setToClean] = useState<Async<LibraryAssetEntry[]>>(pending());

  const loadFacets = useCallback(() => {
    setFacets(pending());
    libraryFacets(tab)
      .then((r) => setFacets({ state: "ready", data: r }))
      .catch(() => setFacets({ state: "error", data: { ok: false } }));
  }, [tab]);
  const loadToClean = useCallback(() => {
    setToClean(pending());
    libraryToClean()
      .then((r) => setToClean({ state: "ready", data: (r.to_clean || []).filter(publicAsset) }))
      .catch(() => setToClean({ state: "error", data: [] }));
  }, []);

  useEffect(() => {
    loadFacets();
  }, [loadFacets]);
  useEffect(() => {
    loadToClean();
  }, [loadToClean]);

  return (
    <section className="mt-t8" data-testid="packs-library">
      <SectionHead
        title={t("packs.libraryTitle")}
        count={assets.state === "ready" ? (assets.data ?? []).length : null}
        sub={t("packs.librarySub")}
      />

      {assets.state === "error" && (
        <AsyncNote kind="error" onRetry={onRetryAssets} testId="packs-library-error" />
      )}
      {assets.state === "empty" || (assets.state === "ready" && (assets.data ?? []).length === 0) ? (
        <p className="text-body text-faint mb-t4" data-testid="packs-library-empty">
          {t("packs.libraryEmpty")}
        </p>
      ) : null}

      <div className="flex flex-wrap gap-t2 mb-t3" role="tablist" data-testid="packs-facets-tabs">
        {FACET_TABS.map((f) => (
          <button
            key={f}
            role="tab"
            aria-selected={tab === f}
            data-testid={`facet-tab-${f}`}
            onClick={() => setTab(f)}
            className={`px-t3 py-t1 rounded-pill text-caption border transition-colors duration-fast ease-tok ${
              tab === f ? "bg-accentSoft text-accent border-lineStrong" : "border-line text-muted"
            }`}
          >
            {t(`packs.facet${f[0].toUpperCase()}${f.slice(1)}`)}
          </button>
        ))}
      </div>

      <FacetRows tab={tab} facets={facets} onRetry={loadFacets} />

      <div className="mt-t6" data-testid="packs-to-clean">
        <h4 className="text-caption font-semibold text-muted">{t("packs.toCleanTitle")}</h4>
        <p className="text-caption text-faint mt-t1 mb-t2">
          {t("packs.toCleanSub", { days: String(7) })}
        </p>
        <AsyncBlock
          state={toClean.state === "ready" ? ((toClean.data ?? []).length ? "ready" : "empty") : toClean.state}
          emptyText={t("packs.toCleanEmpty")}
          onRetry={loadToClean}
          testId="packs-to-clean"
        >
          <div className="space-y-t1" data-testid="packs-to-clean-list">
            {(toClean.data ?? []).map((a) => (
              <div key={a.asset_id} className={ROW_CARD}>
                <span className="flex-1 truncate">{a.title}</span>
                <span className="text-caption text-faint">{a.domain}</span>
              </div>
            ))}
          </div>
        </AsyncBlock>
      </div>
    </section>
  );
}

// B5 §1 — read-only "tool shelf" (判断+工具 双面货架). Configured MCP servers and
// their trust/approval posture; management lives in Integrations ▸ MCP. One fetch
// on entry (list_mcp does not connect), no polling.
function ToolShelf() {
  const { t } = useTranslation();
  const [servers, setServers] = useState<Async<McpServer[]>>(pending());

  const load = useCallback(() => {
    setServers(pending());
    getMcpServers()
      .then((r) => setServers({ state: r.length ? "ready" : "empty", data: r }))
      .catch(() => setServers({ state: "error", data: [] }));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <section className="mt-t8" data-testid="packs-tool-shelf">
      <SectionHead title={t("packs.toolsTitle")} sub={t("packs.toolsSub")} />
      <AsyncBlock
        state={servers.state}
        loadingText={t("packs.loading")}
        emptyText={t("packs.toolsEmpty")}
        onRetry={load}
        testId="packs-tool-shelf"
      >
        <div className="space-y-t2" data-testid="packs-tool-shelf-list">
          {(servers.data ?? []).map((s) => (
            <div key={s.name} className={ROW_CARD} data-testid={`packs-tool-${s.name}`}>
              <span className="flex-1 truncate">{s.name}</span>
              {s.transport === "stdio" && s.stdio_command ? (
                <span className="text-caption font-mono text-faint truncate max-w-[40%]" title={s.stdio_command}>
                  {s.stdio_command}
                </span>
              ) : (
                <span className="text-caption text-faint">{s.transport}</span>
              )}
              <span
                className={`text-caption px-t2 py-t1 rounded-pill border ${
                  s.trust === "trusted"
                    ? "text-accent border-accent/40"
                    : s.trust === "blocked"
                      ? "text-danger border-danger/40"
                      : "text-muted border-line"
                }`}
              >
                {s.trust ?? "gated"}
              </span>
              <span className="text-caption text-faint">
                {s.tool_count != null ? `${s.tool_count} tools` : s.status}
              </span>
            </div>
          ))}
        </div>
      </AsyncBlock>
    </section>
  );
}

function FacetRows({
  tab,
  facets,
  onRetry,
}: {
  tab: FacetTab;
  facets: Async<{ ok: boolean; facet?: string; facet_data?: unknown }>;
  onRetry: () => void;
}) {
  const { t } = useTranslation();
  if (facets.state === "loading") {
    return <AsyncNote kind="loading" text={t("packs.loading")} testId="facet-rows-loading" />;
  }
  if (facets.state === "error" || !facets.data?.ok) {
    return <AsyncNote kind="error" onRetry={onRetry} testId="facet-rows-error" />;
  }
  const fd = facets.data.facet_data as Record<string, LibraryAssetEntry[]> | LibraryAssetEntry[] | undefined;
  if (!fd) return <p className="text-caption text-faint">{t("packs.facetsEmpty")}</p>;

  if (tab === "frequency" && Array.isArray(fd)) {
    return (
      <div className="space-y-t1" data-testid="facet-rows-frequency">
        {(fd as LibraryAssetEntry[]).filter(publicAsset).map((a) => (
          <FacetRow key={a.asset_id} a={a} meta={`${t("packs.facetLifecycle", { lifecycle: a.lifecycle ?? "user" })} · ${t("packs.facetTimesUsed", { count: String((a.usage?.use_count ?? 0)) })}`} />
        ))}
      </div>
    );
  }
  if (tab === "soul" && Array.isArray(fd)) {
    return (
      <div className="space-y-t1" data-testid="facet-rows-soul">
        {(fd as LibraryAssetEntry[]).filter(publicAsset).map((a) => (
          <FacetRow key={a.asset_id} a={a} meta={t("packs.facetLifecycle", { lifecycle: a.lifecycle ?? "soul" })} />
        ))}
      </div>
    );
  }
  const buckets = fd as Record<string, LibraryAssetEntry[]>;
  const keys = Object.keys(buckets).filter((key) => buckets[key].some(publicAsset));
  if (keys.length === 0) return <p className="text-caption text-faint">{t("packs.facetsEmpty")}</p>;
  return (
    <div className="space-y-t3" data-testid={`facet-rows-${tab}`}>
      {keys.map((k) => (
        <div key={k}>
          <div className="text-caption font-semibold text-faint uppercase mb-t1">
            {tab === "time" ? t(`packs.facet${k[0].toUpperCase()}${k.slice(1).replace(/-\w/g, (m) => m[1].toUpperCase())}`) : k}
          </div>
          <div className="space-y-t1">
            {buckets[k].filter(publicAsset).map((a) => (
              <FacetRow key={a.asset_id} a={a} meta={tab === "source" ? a.source : a.domain} />
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

function FacetRow({ a, meta }: { a: LibraryAssetEntry; meta: string }) {
  return (
    <div className={ROW_CARD}>
      <span className="flex-1 truncate">{a.title}</span>
      <span className="text-caption text-faint">{meta}</span>
      <span className="text-caption text-faint font-mono">v{a.version}</span>
    </div>
  );
}
