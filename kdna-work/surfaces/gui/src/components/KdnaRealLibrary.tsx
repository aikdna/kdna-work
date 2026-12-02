import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { Spinner } from "./AutomationQuickstart";
import { isTauri, pickAssetFile, saveKdnaOriginal } from "../tauri";
import {
  libraryAssetRawBytes,
  libraryAssets,
  libraryCatalog,
  libraryCatalogDownload,
  libraryEncyclopedia,
  libraryEncyclopediaRawBytes,
  libraryInstall,
  libraryPersonalAssets,
  libraryStatus,
  libraryUninstall,
  type LibraryAssetEntry,
  type LibraryCatalogItem,
  type LibraryInstallFailure,
  type LibraryStatus,
} from "../api";
import {
  listTasksUsingAsset,
  type AssetTaskAttributionResult,
  type AssetTaskRerunPayload,
} from "../api/kdnaFeedback";
import { listConsolidationProposals } from "../api/memoryConsolidation";
import { getSoulStatus, type SoulStatus } from "../api/soulMemoryNotes";
import { selectBundledSample } from "./KdnaEmbeddedReader";
import type { ReaderSourceDescriptor } from "./KdnaEmbeddedReader/kdnaReaderTypes";
import { displayPersonalTitle, protectedEntry } from "./KdnaPersonalCopy";
import "./KdnaRealLibrary.css";
import "./KdnaPersonal.css";

// Deprecated fallback export retained solely for KdnaReaderHost's mock-backend legacy fallback.
export { KdnaRealReader } from "./KdnaLegacyReaderFallback";

type LibraryFilter = "all" | "personal" | "domain" | "official" | "local";

function compareVersionDesc(a: string, b: string): number {
  const partsA = a.split(".").map((segment) => Number.parseInt(segment, 10));
  const partsB = b.split(".").map((segment) => Number.parseInt(segment, 10));
  const maxLen = Math.max(partsA.length, partsB.length);
  for (let index = 0; index < maxLen; index += 1) {
    const numA = Number.isFinite(partsA[index]) ? partsA[index] : 0;
    const numB = Number.isFinite(partsB[index]) ? partsB[index] : 0;
    if (numA !== numB) return numB - numA;
  }
  return b.localeCompare(a, undefined, { numeric: true, sensitivity: "base" });
}

type AssetVersionGroup = {
  assetId: string;
  versions: LibraryAssetEntry[];
};

function groupAssetsById(entries: LibraryAssetEntry[]): AssetVersionGroup[] {
  const map = new Map<string, LibraryAssetEntry[]>();
  for (const entry of entries) {
    const list = map.get(entry.asset_id);
    if (list) list.push(entry);
    else map.set(entry.asset_id, [entry]);
  }
  return [...map.entries()].map(([assetId, versions]) => ({
    assetId,
    versions: [...versions].sort((left, right) => compareVersionDesc(left.version, right.version)),
  }));
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const sub = bytes.subarray(i, Math.min(i + chunkSize, bytes.length));
    binary += String.fromCharCode(...sub);
  }
  return globalThis.btoa(binary);
}

async function exportBytesToFile(bytes: Uint8Array, suggestedFilename: string): Promise<boolean> {
  if (isTauri()) {
    const res = await saveKdnaOriginal(bytesToBase64(bytes), suggestedFilename);
    return Boolean(res?.saved);
  }
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  const blob = new Blob([copy.buffer], { type: "application/octet-stream" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = suggestedFilename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return true;
}

function isOfficialAsset(entry: LibraryAssetEntry, catalogIds: Set<string>): boolean {
  if (entry.official || entry.builtin) return true;
  if (
    entry.source === "catalog" ||
    entry.source === "official" ||
    entry.source === "builtin" ||
    entry.source === "official-catalog" ||
    entry.source === "official-bundled"
  ) {
    return true;
  }
  return catalogIds.has(entry.asset_id);
}

function isSoulAsset(entry: LibraryAssetEntry): boolean {
  if (entry.soul === true) return true;
  const id = (entry.asset_id || "").toLowerCase();
  return id.includes(":soul:") || id.endsWith(":soul");
}

type LibraryCardCopy = {
  versionCount: (count: number) => string;
  versionSelectLabel: string;
  attributionToggle: string;
  attributionLoading: string;
  attributionError: string;
  attributionEmpty: string;
  attributionSummary: (effective: number, authorizedOnly: number) => string;
  badgeEffective: string;
  badgeAuthorizedOnly: string;
  judgmentsUsed: (count: number) => string;
  rerunAction: string;
};

function getLibraryCardCopy(lang: string): LibraryCardCopy {
  if (lang.toLowerCase().startsWith("zh")) {
    return {
      versionCount: (count) => `共 ${count} 个版本`,
      versionSelectLabel: "切换版本",
      attributionToggle: "使用过此版本的任务",
      attributionLoading: "正在读取任务归因记录…",
      attributionError: "暂时无法读取该版本的任务使用记录。",
      attributionEmpty: "暂无任务使用过此版本。",
      attributionSummary: (effective, authorizedOnly) =>
        `实际精读并生效 ${effective} 条 · 仅授权记录 ${authorizedOnly} 条`,
      badgeEffective: "实际精读生效",
      badgeAuthorizedOnly: "仅授权记录",
      judgmentsUsed: (count) => `${count} 条判断`,
      rerunAction: "以此版本重跑对比",
    };
  }
  return {
    versionCount: (count) => `${count} versions`,
    versionSelectLabel: "Switch version",
    attributionToggle: "Tasks using this version",
    attributionLoading: "Loading task attribution…",
    attributionError: "Could not load tasks for this version.",
    attributionEmpty: "No tasks have used this version yet.",
    attributionSummary: (effective, authorizedOnly) =>
      `${effective} exact-read effective · ${authorizedOnly} authorized only`,
    badgeEffective: "Exact-read effective",
    badgeAuthorizedOnly: "Authorized only",
    judgmentsUsed: (count) => `${count} ${count === 1 ? "judgment" : "judgments"}`,
    rerunAction: "Rerun with this version",
  };
}

type AttributionEntryState = {
  status: "loading" | "ready" | "error";
  data?: AssetTaskAttributionResult;
};

const DEFAULT_EXEMPLAR_FALLBACK: LibraryCatalogItem[] = [
  {
    slug: "human-writing-system",
    asset_id: "asset:human-writing-system",
    version: "1.0.1",
    title: "Human Writing System",
    title_zh: "人性化写作判断体系",
    title_en: "Human Writing System",
    summary_zh: "去除 AI 模板腔、建立真实沟通节奏与表达张力的官方 Apache-2.0 判断示例。",
    summary_en: "Official Apache-2.0 judgment exemplar for authentic, non-robotic writing craft.",
    domain: "writing",
    official: true,
  },
  {
    slug: "code-review-system",
    asset_id: "asset:code-review-system",
    version: "1.0.2",
    title: "Code Review System",
    title_zh: "工程代码审查判断体系",
    title_en: "Code Review System",
    summary_zh: "聚焦正确性、安全边界与可维护性的官方 Apache-2.0 代码审查判断示例。",
    summary_en: "Official Apache-2.0 judgment exemplar for rigorous, high-signal code reviews.",
    domain: "engineering",
    official: true,
  },
];

export function KdnaRealLibrarySection({
  active,
  refreshKey = 0,
  title,
  onOpen,
  onOpenExternal,
  onCreate,
  onCreateSoul,
  onOpenSoul,
  onRerunTask,
  onOpenLocalReader,
  openReaderTabCount = 0,
  onReturnToReader,
  onLibraryMutated,
}: {
  active: boolean;
  refreshKey?: number;
  title?: string;
  onOpen: (entry: LibraryAssetEntry) => void;
  onOpenExternal?: (descriptor: ReaderSourceDescriptor) => void;
  onCreate?: () => void;
  onCreateSoul?: () => void;
  onOpenSoul?: () => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
  onOpenLocalReader?: () => void;
  openReaderTabCount?: number;
  onReturnToReader?: () => void;
  onLibraryMutated?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const isZh = (i18n.resolvedLanguage || i18n.language || "zh").toLowerCase().startsWith("zh");
  const cardCopy = getLibraryCardCopy(i18n.resolvedLanguage || i18n.language || "zh");

  const [status, setStatus] = useState<LibraryStatus | null>(null);
  const [assets, setAssets] = useState<LibraryAssetEntry[]>([]);
  const [personalAssets, setPersonalAssets] = useState<LibraryAssetEntry[]>([]);
  const [soulStatus, setSoulStatus] = useState<SoulStatus | null>(null);
  const [soulCandidateCount, setSoulCandidateCount] = useState<number>(0);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState<LibraryInstallFailure | "picker" | null>(null);

  // Built-in Bilingual KDNA Whitepaper 1.0.2 state
  const [whitepaperLang, setWhitepaperLang] = useState<"zh-CN" | "en">(isZh ? "zh-CN" : "en");
  const [whitepaperBusy, setWhitepaperBusy] = useState<"open" | "export" | null>(null);
  const [whitepaperError, setWhitepaperError] = useState<string | null>(null);

  // Official Exemplars Catalog state (bundled-first, zero polling, explicit 1-shot refresh)
  const [catalogItems, setCatalogItems] = useState<LibraryCatalogItem[]>(DEFAULT_EXEMPLAR_FALLBACK);
  const [catalogRefreshing, setCatalogRefreshing] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [downloadingKey, setDownloadingKey] = useState<string | null>(null);

  // Search, filter pills, version switcher, attribution, uninstall & export
  const [searchQuery, setSearchQuery] = useState("");
  const [activeFilter, setActiveFilter] = useState<LibraryFilter>("all");
  const [selectedVersions, setSelectedVersions] = useState<Record<string, string>>({});
  const [expandedAttribution, setExpandedAttribution] = useState<Record<string, boolean>>({});
  const [attributionMap, setAttributionMap] = useState<Record<string, AttributionEntryState>>({});
  const [deleteTarget, setDeleteTarget] = useState<LibraryAssetEntry | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [exportingKey, setExportingKey] = useState<string | null>(null);

  const importRequest = useRef<symbol | null>(null);
  const visible = useRef(active);
  visible.current = active;

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [nextStatus, nextAssets] = await Promise.all([libraryStatus(), libraryAssets()]);
      setStatus(nextStatus);
      setAssets(Array.isArray(nextAssets.assets) ? nextAssets.assets : []);
      setError(null);
      // Secondary non-blocking metadata hydration (personal Soul lookup, catalog, candidate count).
      const secondary: Promise<unknown>[] = [];
      if (typeof libraryPersonalAssets === "function") {
        secondary.push(
          libraryPersonalAssets().then((res) => {
            if (res?.ok && Array.isArray(res.assets)) setPersonalAssets(res.assets);
          }),
        );
      }
      if (typeof libraryCatalog === "function") {
        secondary.push(
          libraryCatalog({ refresh: false }).then((res) => {
            const rows = res?.items || res?.assets;
            if (res?.ok && Array.isArray(rows) && rows.length > 0) {
              setCatalogItems(rows);
              setCatalogError(null);
            }
          }),
        );
      }
      if (typeof libraryEncyclopedia === "function") {
        secondary.push(libraryEncyclopedia().catch(() => null));
      }
      let soulStatusProvidedCount = false;
      secondary.push(
        getSoulStatus()
          .then((res) => {
            if (res?.ok && (res.initialized || res.asset_id || res.candidates.length > 0 || res.topics.length > 0)) {
              setSoulStatus(res);
              setSoulCandidateCount(res.pending_candidate_count ?? res.candidates.length);
              soulStatusProvidedCount = true;
            }
          })
          .catch(() => null),
      );
      if (typeof listConsolidationProposals === "function") {
        secondary.push(
          listConsolidationProposals({ refresh: false })
            .then((res) => {
              if (!soulStatusProvidedCount && res?.ok) {
                const count =
                  typeof res.pending_count === "number" ? res.pending_count : res.proposals.length;
                setSoulCandidateCount((prev) => (prev > 0 ? prev : count));
              }
            })
            .catch(() => null),
        );
      }
      if (secondary.length > 0) void Promise.allSettled(secondary);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (active) void load();
  }, [active, load, refreshKey]);

  useEffect(() => {
    const onSoulUpdated = () => {
      if (!active) return;
      void getSoulStatus()
        .then((res) => {
          if (res?.ok) {
            setSoulStatus(res);
            setSoulCandidateCount(res.pending_candidate_count ?? res.candidates.length);
          }
        })
        .catch(() => {});
    };
    window.addEventListener("coworker:soul-candidates-updated", onSoulUpdated);
    return () => window.removeEventListener("coworker:soul-candidates-updated", onSoulUpdated);
  }, [active]);

  useEffect(() => {
    if (!active) {
      setImporting(false);
      setImportError(null);
    }
    return () => {
      importRequest.current = null;
    };
  }, [active]);

  const refreshCatalogOnline = async () => {
    if (catalogRefreshing) return;
    setCatalogRefreshing(true);
    setCatalogError(null);
    try {
      const res = await libraryCatalog({ refresh: true });
      const rows = res?.items || res?.assets;
      if (res?.ok && Array.isArray(rows)) {
        setCatalogItems(rows.length > 0 ? rows : DEFAULT_EXEMPLAR_FALLBACK);
      } else {
        setCatalogError(t("kdnaLibrary.real.catalogError"));
      }
    } catch {
      setCatalogError(t("kdnaLibrary.real.catalogError"));
    } finally {
      setCatalogRefreshing(false);
    }
  };

  const openWhitepaperInReader = async () => {
    if (whitepaperBusy) return;
    setWhitepaperBusy("open");
    setWhitepaperError(null);
    const slug = whitepaperLang === "en" ? "kdna-whitepaper-en" : "kdna-whitepaper";
    try {
      try {
        const bundled = await selectBundledSample(slug);
        if (bundled?.openInput && onOpenExternal) {
          onOpenExternal(bundled.openInput);
          return;
        }
      } catch {
        // Fall through to direct HTTP raw-bytes route below.
      }
      const res = await libraryEncyclopediaRawBytes(whitepaperLang);
      if (res.ok && onOpenExternal) {
        onOpenExternal({
          kind: "bytes",
          fileName: res.fileName,
          bytes: res.bytes,
          sha256: res.sha256,
        });
        return;
      }
      setWhitepaperError(t("kdnaLibrary.real.whitepaperUnavailable"));
    } catch {
      setWhitepaperError(t("kdnaLibrary.real.whitepaperUnavailable"));
    } finally {
      setWhitepaperBusy(null);
    }
  };

  const exportWhitepaper = async () => {
    if (whitepaperBusy) return;
    setWhitepaperBusy("export");
    setWhitepaperError(null);
    try {
      const res = await libraryEncyclopediaRawBytes(whitepaperLang);
      if (!res.ok) {
        setWhitepaperError(t("kdnaLibrary.real.whitepaperUnavailable"));
        return;
      }
      await exportBytesToFile(res.bytes, res.fileName);
    } catch {
      setWhitepaperError(t("kdnaLibrary.real.exportFailed"));
    } finally {
      setWhitepaperBusy(null);
    }
  };

  const downloadCatalogItem = async (item: LibraryCatalogItem) => {
    const key = `${item.asset_id}@${item.version}`;
    if (downloadingKey) return;
    setDownloadingKey(key);
    setCatalogError(null);
    try {
      const res = await libraryCatalogDownload({
        asset_id: item.asset_id,
        version: item.version,
        slug: item.slug,
        lang: isZh ? "zh-CN" : "en",
      });
      if (!res.ok) {
        setCatalogError(res.error || t("kdnaLibrary.real.catalogError"));
        return;
      }
      await load();
      onLibraryMutated?.();
    } catch {
      setCatalogError(t("kdnaLibrary.real.catalogError"));
    } finally {
      setDownloadingKey(null);
    }
  };

  const fetchAttribution = useCallback(async (assetId: string, version: string) => {
    const key = `${assetId}@${version}`;
    setAttributionMap((current) => ({ ...current, [key]: { status: "loading" } }));
    try {
      const result = await listTasksUsingAsset(assetId, version);
      if (result.ok) {
        setAttributionMap((current) => ({ ...current, [key]: { status: "ready", data: result } }));
      } else {
        setAttributionMap((current) => ({ ...current, [key]: { status: "error" } }));
      }
    } catch {
      setAttributionMap((current) => ({ ...current, [key]: { status: "error" } }));
    }
  }, []);

  const toggleAttribution = (assetId: string, version: string) => {
    const nextOpen = !expandedAttribution[assetId];
    setExpandedAttribution((current) => ({ ...current, [assetId]: nextOpen }));
    if (nextOpen) {
      const key = `${assetId}@${version}`;
      const existing = attributionMap[key];
      if (!existing || existing.status === "error") {
        void fetchAttribution(assetId, version);
      }
    }
  };

  const handleVersionChange = (assetId: string, nextVersion: string) => {
    setSelectedVersions((current) => ({ ...current, [assetId]: nextVersion }));
    if (expandedAttribution[assetId]) {
      const key = `${assetId}@${nextVersion}`;
      const existing = attributionMap[key];
      if (!existing || existing.status === "error") {
        void fetchAttribution(assetId, nextVersion);
      }
    }
  };

  const importAsset = async (path?: string) => {
    if (!active || importRequest.current) return;
    const request = Symbol();
    importRequest.current = request;
    const current = () => visible.current && importRequest.current === request;
    setImportError(null);
    setImporting(true);
    let chosen: string | null = path ?? null;
    try {
      chosen ??= await pickAssetFile();
      if (!chosen || !current()) return;
      const result = await libraryInstall(chosen);
      if (!current()) return;
      if (result.ok) {
        onOpen(result.entry);
        onLibraryMutated?.();
      } else {
        setImportError(result.reason);
      }
    } catch {
      if (current()) setImportError(chosen ? "unavailable" : "picker");
    } finally {
      if (current()) {
        importRequest.current = null;
        setImporting(false);
      }
    }
  };

  const handleExportAsset = async (entry: LibraryAssetEntry) => {
    const key = `${entry.asset_id}@${entry.version}`;
    if (exportingKey) return;
    setExportingKey(key);
    setActionError(null);
    try {
      const res = await libraryAssetRawBytes(entry.asset_id, entry.version);
      if (!res.ok) {
        setActionError(t("kdnaLibrary.real.exportFailed"));
        return;
      }
      const safeName = `${(entry.title || entry.asset_id).replace(/[^A-Za-z0-9\u4e00-\u9fff._-]+/g, "-")}-${entry.version}.kdna`;
      await exportBytesToFile(res.bytes, safeName);
    } catch {
      setActionError(t("kdnaLibrary.real.exportFailed"));
    } finally {
      setExportingKey(null);
    }
  };

  const confirmDeleteAsset = async () => {
    if (!deleteTarget || deleting) return;
    setDeleting(true);
    setActionError(null);
    try {
      const res = await libraryUninstall(deleteTarget.asset_id, deleteTarget.version, {
        confirmProtected: protectedEntry(deleteTarget),
      });
      if (!res.ok) {
        setActionError(res.error || t("kdnaLibrary.real.deleteFailed"));
        return;
      }
      setDeleteTarget(null);
      await load();
      onLibraryMutated?.();
    } catch {
      setActionError(t("kdnaLibrary.real.deleteFailed"));
    } finally {
      setDeleting(false);
    }
  };

  const allMergedAssets = useMemo(() => {
    const seen = new Set<string>();
    const out: LibraryAssetEntry[] = [];
    for (const entry of [...assets, ...personalAssets]) {
      const key = `${entry.asset_id}@${entry.version}`;
      if (!seen.has(key)) {
        seen.add(key);
        out.push(entry);
      }
    }
    return out;
  }, [assets, personalAssets]);

  const soulAsset = useMemo(() => {
    const candidates = allMergedAssets.filter(isSoulAsset);
    if (!candidates.length) return null;
    return [...candidates].sort((a, b) => compareVersionDesc(a.version, b.version))[0];
  }, [allMergedAssets]);

  const catalogAssetIds = useMemo(
    () => new Set(catalogItems.map((item) => item.asset_id)),
    [catalogItems],
  );

  const visibleAssets = useMemo(
    () => assets.filter((entry) => !protectedEntry(entry) || entry.visibility === "visible"),
    [assets],
  );

  const filteredAssets = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return visibleAssets.filter((entry) => {
      if (activeFilter === "personal" && !protectedEntry(entry)) return false;
      if (activeFilter === "domain" && (protectedEntry(entry) || isOfficialAsset(entry, catalogAssetIds)))
        return false;
      if (activeFilter === "official" && !isOfficialAsset(entry, catalogAssetIds)) return false;
      if (activeFilter === "local" && entry.state === "disabled") return false;
      if (!q) return true;
      return [
        entry.title,
        entry.label,
        entry.asset_id,
        entry.domain,
        entry.summary,
        ...(entry.keywords || []),
      ]
        .filter(Boolean)
        .some((val) => String(val).toLowerCase().includes(q));
    });
  }, [visibleAssets, activeFilter, searchQuery, catalogAssetIds]);

  const groupedAssets = useMemo(() => groupAssetsById(filteredAssets), [filteredAssets]);

  const filterPills: Array<{ id: LibraryFilter; labelKey: string }> = [
    { id: "all", labelKey: "kdnaLibrary.real.filterAll" },
    { id: "personal", labelKey: "kdnaLibrary.real.filterPersonal" },
    { id: "domain", labelKey: "kdnaLibrary.real.filterDomain" },
    { id: "official", labelKey: "kdnaLibrary.real.filterOfficial" },
    { id: "local", labelKey: "kdnaLibrary.real.filterLocal" },
  ];

  return (
    <section className="kdna-real-library" data-testid="kdna-real-library-section">
      {/* Header */}
      <div className="kdna-real-header">
        <div>
          <h2>{title || t("kdnaLibrary.real.libraryTitle")}</h2>
          <p className="kdna-real-hint">{t("kdnaLibrary.real.librarySubtitle")}</p>
        </div>
        <div className="kdna-real-actions">
          {openReaderTabCount > 0 && onReturnToReader && (
            <button
              type="button"
              className="kdna-real-refresh"
              data-testid="kdna-return-to-reader"
              onClick={onReturnToReader}
            >
              {t("kdnaReader.returnToReader", { count: openReaderTabCount })}
            </button>
          )}
          {onOpenLocalReader && (
            <button
              type="button"
              className="kdna-real-refresh"
              data-testid="kdna-open-local-reader"
              onClick={onOpenLocalReader}
            >
              {t("kdnaReader.openLocal")}
            </button>
          )}
          <button
            type="button"
            className="kdna-real-refresh kdna-real-import"
            data-testid="kdna-real-import"
            onClick={() => void importAsset()}
            disabled={!active || importing}
            aria-busy={importing}
          >
            {importing && (
              <span aria-hidden="true">
                <Spinner />
              </span>
            )}
            {t("kdnaLibrary.real.import")}
          </button>
          <button
            type="button"
            className="kdna-real-refresh"
            data-testid="kdna-real-refresh"
            onClick={() => void load()}
            disabled={loading}
          >
            {t("kdnaLibrary.real.refresh")}
          </button>
        </div>
      </div>

      {/* Top Hero Shelf: Book #1 Soul KDNA + Book #2 Built-in Bilingual Whitepaper 1.0.2 */}
      <div
        className="kdna-hero-shelf"
        role="region"
        aria-label={t("kdnaLibrary.real.heroShelfAria")}
        data-testid="kdna-library-hero-shelf"
      >
        {/* Book #1: Soul KDNA Cognitive Mirror (zero external lock clutter) */}
        <article className="kdna-hero-card kdna-hero-soul" data-testid="kdna-hero-soul">
          <div className="kdna-hero-top">
            <span className="kdna-hero-badge">{t("kdnaLibrary.real.soulBookBadge")}</span>
            {soulCandidateCount > 0 && (
              <span className="kdna-hero-pill" data-testid="kdna-hero-soul-candidates">
                {t("kdnaLibrary.real.soulBookCandidates", { count: soulCandidateCount })}
              </span>
            )}
          </div>
          <h3 className="kdna-hero-title">
            {soulAsset
              ? protectedEntry(soulAsset)
                ? displayPersonalTitle(soulAsset, t("kdnaLibrary.real.soulBookTitle"))
                : soulAsset.title || t("kdnaLibrary.real.soulBookTitle")
              : t("kdnaLibrary.real.soulBookTitle")}
          </h3>
          <p className="kdna-hero-desc">{t("kdnaLibrary.real.soulBookDesc")}</p>
          <div className="kdna-hero-footer">
            <span className="kdna-hero-status">
              {soulStatus?.initialized
                ? t("kdnaLibrary.real.soulBookReady", { version: soulStatus.version })
                : soulAsset
                  ? t("kdnaLibrary.real.soulBookReady", { version: soulAsset.version })
                  : t("kdnaLibrary.real.soulBookEmpty")}
            </span>
            <button
              type="button"
              className="kdna-hero-btn is-primary"
              data-testid={soulStatus?.initialized || soulAsset ? "kdna-hero-soul-open" : "kdna-hero-soul-create"}
              onClick={() => {
                if (onOpenSoul) {
                  onOpenSoul();
                  return;
                }
                const ev = new CustomEvent("coworker:open-soul-kdna", { cancelable: true });
                window.dispatchEvent(ev);
                if (ev.defaultPrevented) return;
                if (soulAsset) {
                  onOpen(soulAsset);
                } else if (onCreateSoul) {
                  onCreateSoul();
                } else {
                  onCreate?.();
                }
              }}
            >
              {soulStatus?.initialized || soulAsset
                ? t("kdnaLibrary.real.soulBookOpen")
                : t("kdnaLibrary.real.soulBookCreate")}
            </button>
          </div>
        </article>

        {/* Book #2: Built-in Bilingual KDNA Whitepaper 1.0.2 */}
        <article className="kdna-hero-card kdna-hero-whitepaper" data-testid="kdna-hero-whitepaper">
          <div className="kdna-hero-top">
            <span className="kdna-hero-badge">{t("kdnaLibrary.real.whitepaperBadge")}</span>
            <div className="kdna-lang-seg" role="group" aria-label={t("settings.language")}>
              <button
                type="button"
                className={whitepaperLang === "zh-CN" ? "is-active" : ""}
                aria-pressed={whitepaperLang === "zh-CN"}
                data-testid="kdna-whitepaper-lang-zh"
                onClick={() => setWhitepaperLang("zh-CN")}
              >
                {t("kdnaLibrary.real.whitepaperLangZh")}
              </button>
              <button
                type="button"
                className={whitepaperLang === "en" ? "is-active" : ""}
                aria-pressed={whitepaperLang === "en"}
                data-testid="kdna-whitepaper-lang-en"
                onClick={() => setWhitepaperLang("en")}
              >
                {t("kdnaLibrary.real.whitepaperLangEn")}
              </button>
            </div>
          </div>
          <h3 className="kdna-hero-title">
            {t("kdnaLibrary.real.whitepaperTitle")}
            <span className="kdna-hero-ver">{t("kdnaLibrary.real.whitepaperVersion")}</span>
          </h3>
          <p className="kdna-hero-desc">{t("kdnaLibrary.real.whitepaperDesc")}</p>
          {whitepaperError && (
            <p className="kdna-hero-error" role="alert">
              {whitepaperError}
            </p>
          )}
          <div className="kdna-hero-footer">
            <span className="kdna-hero-status">{t("kdnaLibrary.real.catalogBadgeBuiltIn")}</span>
            <div className="kdna-hero-actions">
              <button
                type="button"
                className="kdna-hero-btn is-primary"
                data-testid="kdna-whitepaper-open"
                disabled={whitepaperBusy !== null}
                onClick={() => void openWhitepaperInReader()}
              >
                {whitepaperBusy === "open"
                  ? t("kdnaLibrary.real.whitepaperOpening")
                  : t("kdnaLibrary.real.whitepaperOpen")}
              </button>
              <button
                type="button"
                className="kdna-hero-btn"
                data-testid="kdna-whitepaper-export"
                disabled={whitepaperBusy !== null}
                onClick={() => void exportWhitepaper()}
              >
                {whitepaperBusy === "export"
                  ? t("kdnaLibrary.real.whitepaperExporting")
                  : t("kdnaLibrary.real.whitepaperExport")}
              </button>
            </div>
          </div>
        </article>
      </div>

      {/* Official Exemplars / Catalog Section (zero polling; explicit 1-shot refresh) */}
      <section className="kdna-catalog-section" data-testid="kdna-library-catalog">
        <div className="kdna-catalog-head">
          <div>
            <h3>{t("kdnaLibrary.real.exemplarsCatalogTitle")}</h3>
            <p>{t("kdnaLibrary.real.catalogSubtitle")}</p>
          </div>
          <button
            type="button"
            className="kdna-real-refresh"
            data-testid="kdna-catalog-refresh"
            disabled={catalogRefreshing}
            onClick={() => void refreshCatalogOnline()}
          >
            {catalogRefreshing
              ? t("kdnaLibrary.real.catalogRefreshing")
              : t("kdnaLibrary.real.catalogRefreshOnline")}
          </button>
        </div>
        {catalogError && (
          <p className="kdna-real-notice" role="status" data-testid="kdna-catalog-error">
            {catalogError}
          </p>
        )}
        <div className="kdna-catalog-grid">
          {catalogItems.map((item) => {
            const key = `${item.asset_id}@${item.version}`;
            const installedEntry = allMergedAssets.find(
              (a) => a.asset_id === item.asset_id && (!item.version || a.version === item.version),
            );
            const isBuiltIn = Boolean(item.builtin || item.built_in);
            const isInstalled = Boolean(installedEntry || item.installed || item.downloaded);
            const displayTitle = (isZh ? item.title_zh : item.title_en) || item.title || item.asset_id;
            const displaySummary = (isZh ? item.summary_zh : item.summary_en) || item.summary || "";
            const isBusy = downloadingKey === key;
            return (
              <div
                key={key}
                className="kdna-catalog-card"
                data-testid={`kdna-catalog-item-${item.slug || item.asset_id}`}
              >
                <div className="kdna-catalog-card-top">
                  <strong>{displayTitle}</strong>
                  <span className="kdna-catalog-ver">{item.version}</span>
                </div>
                {displaySummary && <p className="kdna-catalog-summary">{displaySummary}</p>}
                <div className="kdna-catalog-card-foot">
                  {isBuiltIn ? (
                    <span className="kdna-catalog-badge is-ready" data-testid="kdna-catalog-badge-builtin">
                      {t("kdnaLibrary.real.catalogBadgeBuiltIn")}
                    </span>
                  ) : isInstalled ? (
                    <span className="kdna-catalog-badge is-ready" data-testid="kdna-catalog-badge-downloaded">
                      {t("kdnaLibrary.real.catalogBadgeDownloaded")}
                    </span>
                  ) : (
                    <span className="kdna-catalog-domain">{item.domain || t("kdnaLibrary.real.domainUnclassified")}</span>
                  )}
                  {installedEntry ? (
                    <button
                      type="button"
                      className="kdna-real-refresh"
                      onClick={() => onOpen(installedEntry)}
                    >
                      {t("kdnaLibrary.real.catalogOpen")}
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="kdna-real-refresh kdna-real-import"
                      data-testid={`kdna-catalog-download-${item.slug || item.asset_id}`}
                      disabled={Boolean(downloadingKey)}
                      onClick={() => void downloadCatalogItem(item)}
                    >
                      {isBusy ? t("kdnaLibrary.real.catalogDownloading") : t("kdnaLibrary.real.catalogDownload")}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {importError && (
        <p className="kdna-real-notice" role="alert">
          {t(`kdnaLibrary.real.importErrors.${importError}`)}
        </p>
      )}
      {actionError && (
        <p className="kdna-real-notice" role="alert" data-testid="kdna-library-action-error">
          {actionError}
        </p>
      )}

      {/* Search Bar & Filter Pills */}
      <div className="kdna-library-toolbar">
        <div className="kdna-library-search-wrap">
          <Icon name="search" size={14} className="text-muted shrink-0" />
          <input
            type="search"
            className="kdna-library-search-input"
            data-testid="kdna-library-search"
            placeholder={t("kdnaLibrary.real.searchPlaceholder")}
            aria-label={t("kdnaLibrary.real.searchPlaceholder")}
            value={searchQuery}
            onChange={(event) => setSearchQuery(event.target.value)}
          />
        </div>
        <div className="kdna-library-filters" role="group" aria-label={t("kdnaLibrary.filters")} data-testid="kdna-library-filters">
          {filterPills.map((pill) => (
            <button
              key={pill.id}
              type="button"
              className={`kdna-filter-pill${activeFilter === pill.id ? " is-active" : ""}`}
              aria-pressed={activeFilter === pill.id}
              data-testid={`kdna-library-filter-${pill.id}`}
              onClick={() => setActiveFilter(pill.id)}
            >
              {t(pill.labelKey)}
            </button>
          ))}
        </div>
      </div>

      {loading && <p className="kdna-real-notice">{t("kdnaLibrary.real.loading")}</p>}
      {error && (
        <p className="kdna-real-notice" role="alert" data-testid="kdna-real-unreadable">
          {t("kdnaLibrary.real.unreadable")} <code>{error}</code>
        </p>
      )}
      {!loading && !error && visibleAssets.length === 0 && (
        <p className="kdna-real-notice" data-testid="kdna-real-empty">
          {assets.some(protectedEntry) ? t("kdnaPersonal.noOtherRealAssets") : t("kdnaLibrary.real.empty")}
        </p>
      )}
      {!loading && !error && visibleAssets.length > 0 && groupedAssets.length === 0 && (
        <p className="kdna-real-notice" data-testid="kdna-library-no-matches">
          {t("kdnaLibrary.real.noMatchingAssets")}
        </p>
      )}

      {/* User Domain & Personal Encrypted Assets Grid */}
      {groupedAssets.length > 0 && (
        <ul className="kdna-real-grid" data-testid="kdna-real-asset-grid">
          {groupedAssets.map((group) => {
            const preferredVersion = selectedVersions[group.assetId];
            const entry =
              group.versions.find((item) => item.version === preferredVersion) || group.versions[0];
            const isProt = protectedEntry(entry);
            const isOfficial = isOfficialAsset(entry, catalogAssetIds);
            const attrKey = `${entry.asset_id}@${entry.version}`;
            const attrOpen = !!expandedAttribution[group.assetId];
            const attrState = attributionMap[attrKey];
            const displayTitle = isProt
              ? displayPersonalTitle(entry, t("kdnaPersonal.neutralTitle"))
              : entry.title || entry.asset_id;
            return (
              <li
                key={group.assetId}
                className="kdna-asset-card"
                data-testid="kdna-real-asset-card"
                data-asset-id={group.assetId}
              >
                <button
                  type="button"
                  className="kdna-real-row"
                  data-testid="kdna-real-asset-row"
                  data-status={entry.read_status || "not_read"}
                  data-protected={String(isProt)}
                  onClick={() => onOpen(entry)}
                >
                  <span className="kdna-real-row-main">
                    <span className="kdna-asset-title-line">
                      <strong>{displayTitle}</strong>
                      <span className="kdna-asset-ver-pill">{entry.version}</span>
                    </span>
                    {entry.summary && <span className="kdna-asset-summary">{entry.summary}</span>}
                    <span className="kdna-asset-tags">
                      {isProt ? (
                        <span className="kdna-asset-tag is-protected">
                          <Icon name="shield" size={12} />
                          {t("kdnaPersonal.sectionTitle")}
                        </span>
                      ) : (
                        <span className="kdna-asset-tag">
                          {entry.domain || t("kdnaLibrary.real.domainUnclassified")}
                        </span>
                      )}
                      {isOfficial && (
                        <span className="kdna-asset-tag is-official">{t("kdnaLibrary.real.filterOfficial")}</span>
                      )}
                    </span>
                  </span>
                  <Icon name="chevronRight" size={16} className="text-muted shrink-0" />
                </button>

                <div
                  className="kdna-asset-card-tools"
                  data-testid="kdna-real-card-tools"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    {group.versions.length > 1 && (
                      <span className="inline-flex items-center gap-1.5" data-testid="kdna-real-version-switcher">
                        <span>{cardCopy.versionCount(group.versions.length)}</span>
                        <select
                          aria-label={cardCopy.versionSelectLabel}
                          data-testid="kdna-real-version-select"
                          value={entry.version}
                          onChange={(event) => handleVersionChange(group.assetId, event.target.value)}
                          className="rounded border border-line bg-paper px-2 py-0.5 text-caption text-ink"
                        >
                          {group.versions.map((ver) => (
                            <option key={ver.version} value={ver.version}>
                              {ver.version}
                            </option>
                          ))}
                        </select>
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      className="kdna-card-action-btn"
                      aria-expanded={attrOpen}
                      data-testid="kdna-real-attribution-toggle"
                      onClick={() => toggleAttribution(entry.asset_id, entry.version)}
                    >
                      {cardCopy.attributionToggle}
                    </button>
                    {!isProt && (
                      <button
                        type="button"
                        className="kdna-card-action-btn"
                        data-testid="kdna-real-export"
                        disabled={exportingKey === attrKey}
                        onClick={() => void handleExportAsset(entry)}
                      >
                        {t("kdnaLibrary.real.exportAction")}
                      </button>
                    )}
                    <button
                      type="button"
                      className="kdna-card-action-btn is-danger"
                      data-testid="kdna-real-delete"
                      onClick={() => {
                        setActionError(null);
                        setDeleteTarget(entry);
                      }}
                    >
                      {t("kdnaLibrary.real.deleteAction")}
                    </button>
                  </div>
                </div>

                {attrOpen && (
                  <div
                    className="mt-1 rounded border border-line bg-paper px-3 py-2 text-caption"
                    data-testid="kdna-real-attribution-panel"
                  >
                    {(!attrState || attrState.status === "loading") && (
                      <p className="text-muted">{cardCopy.attributionLoading}</p>
                    )}
                    {attrState?.status === "error" && (
                      <p className="text-muted" role="alert">
                        {cardCopy.attributionError}
                      </p>
                    )}
                    {attrState?.status === "ready" && attrState.data && (
                      <div className="space-y-2">
                        <p className="text-muted" data-testid="kdna-real-attribution-summary">
                          {cardCopy.attributionSummary(
                            attrState.data.summary.effective_count,
                            attrState.data.summary.authorized_only_count,
                          )}
                        </p>
                        {attrState.data.tasks.length === 0 ? (
                          <p className="text-muted" data-testid="kdna-real-attribution-empty">
                            {cardCopy.attributionEmpty}
                          </p>
                        ) : (
                          <ul className="space-y-2" style={{ listStyle: "none", padding: 0, margin: 0 }}>
                            {attrState.data.tasks.map((task) => (
                              <li
                                key={task.task_id}
                                className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-2"
                                data-testid="kdna-real-attribution-task"
                                data-attribution-kind={task.attribution_kind}
                              >
                                <div className="min-w-0 flex-1">
                                  <div className="flex flex-wrap items-center gap-2">
                                    <strong className="text-ink">{task.text || task.task_id}</strong>
                                    <span className="rounded border border-line px-1.5 py-0.5 text-muted">
                                      {task.effective ? cardCopy.badgeEffective : cardCopy.badgeAuthorizedOnly}
                                    </span>
                                  </div>
                                  <div className="text-muted">
                                    <code>{task.last_used_at || task.created_at}</code>
                                    {" · "}
                                    <span>{cardCopy.judgmentsUsed(task.judgment_ids.length)}</span>
                                    {" · "}
                                    <code>{task.state}</code>
                                  </div>
                                </div>
                                {onRerunTask && (
                                  <button
                                    type="button"
                                    className="kdna-real-refresh"
                                    data-testid="kdna-real-attribution-rerun"
                                    onClick={() => onRerunTask(task.rerun_payload)}
                                  >
                                    {cardCopy.rerunAction}
                                  </button>
                                )}
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {/* Collapsed Technical Details & Local Path Import Inspector Drawer */}
      <details className="kdna-tech-inspector" data-testid="kdna-library-tech-inspector">
        <summary>{t("kdnaLibrary.real.techInspectorSummary")}</summary>
        <div className="kdna-tech-inspector-body">
          {status && (
            <p className="kdna-real-meta" data-testid="kdna-real-status">
              <span>
                {t("kdnaLibrary.real.root")}: <code>{status.root}</code>
              </span>
              <span>
                {t("kdnaLibrary.real.indexHealth")}: <code>{status.index_health}</code>
              </span>
              <span>{t("kdnaLibrary.real.count", { count: status.asset_count ?? assets.length })}</span>
            </p>
          )}
          <form
            className="kdna-tech-import-form"
            onSubmit={(event) => {
              event.preventDefault();
              const path = new FormData(event.currentTarget).get("asset");
              if (typeof path === "string" && path.trim()) void importAsset(path.trim());
            }}
          >
            <label>
              <span>{t("kdnaLibrary.real.importPathLabel")}</span>
              <input name="asset" type="text" required autoComplete="off" spellCheck={false} />
            </label>
            <button type="submit" className="kdna-real-refresh" disabled={!active || importing}>
              {importing && (
                <span aria-hidden="true">
                  <Spinner />
                </span>
              )}
              {t("kdnaLibrary.real.importPathAction")}
            </button>
          </form>
          {visibleAssets.length > 0 && (
            <dl className="kdna-tech-digests">
              {visibleAssets.map((entry) => (
                <div key={`${entry.asset_id}@${entry.version}`}>
                  <dt>
                    <code>{`${entry.asset_id}@${entry.version}`}</code>
                  </dt>
                  <dd>
                    <code>{entry.asset_sha256 || entry.sha256 || "—"}</code>
                  </dd>
                </div>
              ))}
            </dl>
          )}
        </div>
      </details>

      {/* Delete / Uninstall Confirmation Modal (incl. confirmed protected uninstall) */}
      {deleteTarget && (
        <div className="kdna-personal-dialog-backdrop">
          <div
            className="kdna-personal-dialog"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="kdna-delete-title"
            data-testid="kdna-delete-dialog"
          >
            <h2 id="kdna-delete-title">{t("kdnaLibrary.real.deleteConfirmTitle")}</h2>
            <p>
              {t(
                protectedEntry(deleteTarget)
                  ? "kdnaLibrary.real.deleteProtectedConfirmBody"
                  : "kdnaLibrary.real.deleteConfirmBody",
                {
                  title: protectedEntry(deleteTarget)
                    ? displayPersonalTitle(deleteTarget, t("kdnaPersonal.neutralTitle"))
                    : deleteTarget.title || deleteTarget.asset_id,
                  version: deleteTarget.version,
                },
              )}
            </p>
            <div className="kdna-personal-footer-actions">
              <button
                type="button"
                className="kdna-personal-primary"
                disabled={deleting}
                data-testid="kdna-delete-confirm"
                onClick={() => void confirmDeleteAsset()}
              >
                {t(
                  protectedEntry(deleteTarget)
                    ? "kdnaLibrary.real.deleteProtectedConfirmButton"
                    : "kdnaLibrary.real.deleteConfirmButton",
                )}
              </button>
              <button
                type="button"
                className="kdna-personal-text"
                disabled={deleting}
                onClick={() => setDeleteTarget(null)}
              >
                {t("common.cancel")}
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
