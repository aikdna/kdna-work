import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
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
  libraryProtectedImport,
  libraryProtectedInspect,
  libraryStatus,
  libraryUninstall,
  type LibraryAssetEntry,
  type LibraryCatalogItem,
  type LibraryInstallFailure,
  type ProtectedCreateResult,
  type ProtectedInspectResult,
  type ProtectedSlot,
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
import {
  displayPersonalTitle,
  personalErrorKey,
  protectedEntry,
  passwordSlot,
  recoverySlotIndex,
} from "./KdnaPersonalCopy";
import { KdnaPersonalRecoveryPanel } from "./KdnaPersonalRecoveryPanel";
import "./KdnaRealLibrary.css";
import "./KdnaPersonal.css";

// Deprecated fallback export retained solely for KdnaReaderHost's mock-backend legacy fallback.
export { KdnaRealReader } from "./KdnaLegacyReaderFallback";

export type AssetAccessKind = "open" | "encrypted" | "licensed";
type LibraryFilter = "all" | "open" | "encrypted";

export function resolveAssetAccessKind(entry: LibraryAssetEntry): AssetAccessKind {
  if (protectedEntry(entry)) return "encrypted";
  const src = (entry.source || "").toLowerCase();
  if (src === "online-license" || src === "licensed" || src === "remote-license") {
    return "licensed";
  }
  return "open";
}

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

function isWhitepaperCatalogItem(item: LibraryCatalogItem): boolean {
  const slug = (item.slug || "").toLowerCase();
  const id = (item.asset_id || "").toLowerCase();
  const title = `${item.title || ""} ${item.title_zh || ""} ${item.title_en || ""}`.toLowerCase();
  return (
    slug.includes("whitepaper") ||
    id.includes("whitepaper") ||
    title.includes("whitepaper") ||
    title.includes("白皮书")
  );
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

type ProtectedImportModalState = {
  path: string;
  inspection: ProtectedInspectResult;
  code: string;
  label: string;
  keepEncryptedOriginal: boolean;
  busy: boolean;
  error: string;
  result: ProtectedCreateResult | null;
  copiedRecovery: boolean;
};

const DEFAULT_EXEMPLAR_FALLBACK: LibraryCatalogItem[] = [
  {
    slug: "human-writing-system",
    asset_id: "asset:human-writing-system",
    version: "1.0.1",
    title: "Human Writing System",
    title_zh: "「活人感写作」判断系统",
    title_en: "Human Writing System",
    summary_zh: "去除模板腔与机械感，在清晰、克制与自然表达之间建立写作判断标准。",
    summary_en: "Judgment standards for authentic, natural writing free of robotic phrasing.",
    domain: "writing",
    official: true,
  },
  {
    slug: "code-review-system",
    asset_id: "asset:code-review-system",
    version: "1.0.2",
    title: "Code Review System",
    title_zh: "「代码审查」判断系统",
    title_en: "Code Review System",
    summary_zh: "围绕正确性、安全红线与可维护性做高信号代码审查，区分阻塞项与建议项。",
    summary_en: "High-signal code review standards covering correctness, safety, and maintainability.",
    domain: "engineering",
    official: true,
  },
];

export function KdnaRealLibrarySection({
  active,
  ownerId = "",
  refreshKey = 0,
  title,
  previewEntry,
  onOpen,
  onOpenExternal,
  onCreate,
  onCreateSoul,
  onOpenSoul,
  onProtectAsset,
  onRerunTask,
  onLibraryMutated,
}: {
  active: boolean;
  ownerId?: string;
  refreshKey?: number;
  title?: string;
  previewEntry?: ReactNode;
  onOpen: (entry: LibraryAssetEntry) => void;
  onOpenExternal?: (descriptor: ReaderSourceDescriptor) => void;
  onCreate?: () => void;
  onCreateSoul?: () => void;
  onOpenSoul?: () => void;
  onProtectAsset?: (entry: LibraryAssetEntry) => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
  onOpenLocalReader?: () => void;
  openReaderTabCount?: number;
  onReturnToReader?: () => void;
  onLibraryMutated?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const isZh = (i18n.resolvedLanguage || i18n.language || "zh").toLowerCase().startsWith("zh");
  const cardCopy = getLibraryCardCopy(i18n.resolvedLanguage || i18n.language || "zh");

  const [assets, setAssets] = useState<LibraryAssetEntry[]>([]);
  const [personalAssets, setPersonalAssets] = useState<LibraryAssetEntry[]>([]);
  const [soulStatus, setSoulStatus] = useState<SoulStatus | null>(null);
  const [soulCandidateCount, setSoulCandidateCount] = useState<number>(0);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState<LibraryInstallFailure | "picker" | null>(null);
  const [protectedImport, setProtectedImport] = useState<ProtectedImportModalState | null>(null);
  const importFormatNote = useId();

  // Built-in Bilingual KDNA Whitepaper 2.1.0 state
  const [whitepaperLang, setWhitepaperLang] = useState<"zh-CN" | "en">(isZh ? "zh-CN" : "en");
  const [whitepaperEditions, setWhitepaperEditions] = useState<{
    fallback: { version: string; judgmentCount: number };
    byLang: Record<string, { version: string; judgmentCount: number }>;
  } | null>(null);
  const [whitepaperBusy, setWhitepaperBusy] = useState<"open" | "export" | null>(null);
  const [whitepaperError, setWhitepaperError] = useState<string | null>(null);

  // Official Exemplars Catalog state (bundled-first, zero polling, explicit 1-shot refresh)
  const [catalogItems, setCatalogItems] = useState<LibraryCatalogItem[]>(DEFAULT_EXEMPLAR_FALLBACK);
  const [catalogRefreshing, setCatalogRefreshing] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [downloadingKey, setDownloadingKey] = useState<string | null>(null);

  // Unified My Assets search, protection filter pills, version switcher, attribution, card overflow menu, recovery & delete
  const [searchQuery, setSearchQuery] = useState("");
  const [activeFilter, setActiveFilter] = useState<LibraryFilter>("all");
  const [selectedVersions, setSelectedVersions] = useState<Record<string, string>>({});
  const [expandedAttribution, setExpandedAttribution] = useState<Record<string, boolean>>({});
  const [attributionMap, setAttributionMap] = useState<Record<string, AttributionEntryState>>({});
  const [openMenuAssetId, setOpenMenuAssetId] = useState<string | null>(null);
  const [recoveryTarget, setRecoveryTarget] = useState<LibraryAssetEntry | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<LibraryAssetEntry | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [exportingKey, setExportingKey] = useState<string | null>(null);

  const importRequest = useRef<symbol | null>(null);
  const soulStatusRequest = useRef(0);
  const visible = useRef(active);
  visible.current = active;

  const formatDomainLabel = useCallback(
    (raw?: string): string => {
      const clean = (raw || "").trim();
      if (!clean) return t("kdnaLibrary.real.domainUnclassified");
      const key = clean.toLowerCase();
      if (
        key === "writing" ||
        key === "engineering" ||
        key === "personal" ||
        key === "design" ||
        key === "research" ||
        key === "communication"
      ) {
        return t(`kdnaLibrary.real.domainLabels.${key}`);
      }
      return clean;
    },
    [t],
  );

  const refreshSoulStatus = useCallback(async () => {
    const request = ++soulStatusRequest.current;
    const res = await getSoulStatus().catch(() => null);
    if (!visible.current || request !== soulStatusRequest.current || !res?.ok) return false;
    setSoulStatus(res);
    if (res.initialized) setSoulCandidateCount(res.locked ? 0 : res.pending_candidate_count);
    return res.initialized;
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [, nextAssets] = await Promise.all([libraryStatus(), libraryAssets()]);
      setAssets(Array.isArray(nextAssets.assets) ? nextAssets.assets : []);
      setError(null);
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
        secondary.push(
          libraryEncyclopedia()
            .then((res) => {
              if (!res?.ok) return;
              const topVersion = typeof res.version === "string" ? res.version.trim() : "";
              const topCount =
                typeof res.judgmentCount === "number" && res.judgmentCount > 0 ? res.judgmentCount : 40;
              const byLang: Record<string, { version: string; judgmentCount: number }> = {};
              const recordVariant = (langKey: string, item?: { version?: string; judgmentCount?: number }) => {
                if (!langKey || !item) return;
                const v = (typeof item.version === "string" && item.version.trim()) || topVersion;
                const c =
                  typeof item.judgmentCount === "number" && item.judgmentCount > 0
                    ? item.judgmentCount
                    : topCount;
                if (v) byLang[langKey] = { version: v, judgmentCount: c };
              };
              if (res.editions) {
                for (const [k, item] of Object.entries(res.editions)) recordVariant(k, item);
              }
              for (const item of res.variants || res.samples || []) {
                if (item?.lang) recordVariant(item.lang, item);
              }
              const fallbackVersion =
                topVersion ||
                (typeof res.selected?.version === "string" && res.selected.version.trim()) ||
                byLang["zh-CN"]?.version ||
                byLang.en?.version ||
                "";
              if (fallbackVersion || Object.keys(byLang).length > 0) {
                setWhitepaperEditions({
                  fallback: { version: fallbackVersion || "2.1.0", judgmentCount: topCount },
                  byLang,
                });
              }
            })
            .catch(() => null),
        );
      }
      let soulStatusProvidedCount = false;
      secondary.push(
        refreshSoulStatus().then((providedCount) => { soulStatusProvidedCount = providedCount; }),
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
  }, [refreshSoulStatus]);

  useEffect(() => {
    if (active) void load();
  }, [active, load, refreshKey]);

  useEffect(() => {
    const onSoulUpdated = () => {
      if (active) void refreshSoulStatus();
    };
    window.addEventListener("coworker:soul-candidates-updated", onSoulUpdated);
    return () => window.removeEventListener("coworker:soul-candidates-updated", onSoulUpdated);
  }, [active, refreshSoulStatus]);

  useEffect(() => {
    if (!active) {
      setImporting(false);
      setImportError(null);
      setOpenMenuAssetId(null);
      setProtectedImport((prev) => (prev ? { ...prev, code: "" } : null));
    }
    return () => {
      importRequest.current = null;
    };
  }, [active]);

  useEffect(() => {
    if (!openMenuAssetId) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (!target?.closest?.(`[data-card-menu-owner="${CSS.escape(openMenuAssetId)}"]`)) {
        setOpenMenuAssetId(null);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpenMenuAssetId(null);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [openMenuAssetId]);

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
    const displayTitle =
      whitepaperLang === "en" ? t("kdnaReader.whitepaperTitleEn") : t("kdnaReader.whitepaperTitleZh");
    try {
      try {
        const bundled = await selectBundledSample(slug);
        if (bundled?.openInput && onOpenExternal) {
          onOpenExternal({
            ...bundled.openInput,
            title: bundled.openInput.title || displayTitle,
            builtIn: true,
          });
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
          title: displayTitle,
          builtIn: true,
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
    setOpenMenuAssetId(null);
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
      } else if (result.reason === "protected") {
        // Auto-detect encrypted .kdna and transition smoothly into unlock/import modal.
        try {
          const inspected = await libraryProtectedInspect(chosen);
          if (!current()) return;
          if (inspected?.ok) {
            setProtectedImport({
              path: chosen,
              inspection: inspected,
              code: "",
              label: "",
              keepEncryptedOriginal: false,
              busy: false,
              error: "",
              result: null,
              copiedRecovery: false,
            });
            return;
          }
        } catch {
          // Fall through to protected notice below when inspection endpoint is unavailable.
        }
        if (current()) setImportError("protected");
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

  const submitProtectedImport = async () => {
    if (!protectedImport || protectedImport.busy || !protectedImport.code.trim()) return;
    const { path, inspection, code, label } = protectedImport;
    if (!protectedHasRecovery && !protectedIsPasswordImport) return;

    setProtectedImport((prev) => (prev ? { ...prev, busy: true, error: "" } : null));
    try {
      const out = await libraryProtectedImport(
        protectedIsPasswordImport
          ? {
              path,
              password: code,
              slot_index: protectedPasswordSlot?.index,
              label: label.trim() || undefined,
              rewrap_to_vault: protectedRewrapToVault,
            }
          : {
              path,
              recovery_code: code,
              slot_index: recoverySlotIndex(inspection.slots) ?? undefined,
              label: label.trim() || undefined,
            },
      );
      if (!visible.current) return;
      if (!out?.ok) {
        setProtectedImport((prev) =>
          prev
            ? { ...prev, busy: false, code: "", error: t(personalErrorKey(out?.code)) }
            : null,
        );
        return;
      }
      setProtectedImport((prev) =>
        prev
          ? { ...prev, busy: false, code: "", error: "", result: out, copiedRecovery: false }
          : null,
      );
      await load();
      onLibraryMutated?.();
    } catch {
      if (visible.current) {
        setProtectedImport((prev) =>
          prev
            ? {
                ...prev,
                busy: false,
                code: "",
                error: t("kdnaPersonal.errors.KDNA_PROTECTION_UNKNOWN"),
              }
            : null,
        );
      }
    }
  };

  const handleExportAsset = async (entry: LibraryAssetEntry) => {
    setOpenMenuAssetId(null);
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
  const needsSoulSetup = soulStatus?.initialized === false && !soulStatus.locked && !soulAsset;
  const soulVersion = soulStatus?.initialized ? soulStatus.version : soulAsset?.version;
  let soulStatusLabel = "";
  if (soulStatus?.locked) soulStatusLabel = t("kdnaLibrary.real.soulAssetLocked");
  else if (soulVersion) soulStatusLabel = t("kdnaLibrary.real.soulAssetReady", { version: soulVersion });
  else if (needsSoulSetup) soulStatusLabel = t("kdnaLibrary.real.soulAssetEmpty");

  // Filter built-in KDNA Whitepaper out of Featured Official Exemplars (it already sits in top Hero Shelf).
  const displayCatalogItems = useMemo(
    () => catalogItems.filter((item) => !isWhitepaperCatalogItem(item)),
    [catalogItems],
  );

  const catalogAssetIds = useMemo(
    () => new Set(catalogItems.map((item) => item.asset_id)),
    [catalogItems],
  );

  // Unified user library: merges plaintext domain assets & encrypted personal assets (excluding pinned Soul KDNA).
  const unifiedUserAssets = useMemo(
    () => allMergedAssets.filter((entry) => !isSoulAsset(entry)),
    [allMergedAssets],
  );

  const filteredAssets = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return unifiedUserAssets.filter((entry) => {
      const accessKind = resolveAssetAccessKind(entry);
      if (activeFilter === "open" && accessKind !== "open") return false;
      if (activeFilter === "encrypted" && accessKind !== "encrypted") return false;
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
  }, [unifiedUserAssets, activeFilter, searchQuery]);

  const groupedAssets = useMemo(() => groupAssetsById(filteredAssets), [filteredAssets]);

  const filterPills: Array<{ id: LibraryFilter; labelKey: string }> = [
    { id: "all", labelKey: "kdnaLibrary.real.filterAll" },
    { id: "open", labelKey: "kdnaLibrary.real.filterOpen" },
    { id: "encrypted", labelKey: "kdnaLibrary.real.filterPersonal" },
  ];

  const protectedSlots: ProtectedSlot[] = protectedImport?.inspection.slots || [];
  const protectedHasRecovery =
    protectedImport?.inspection.has_recovery === true ||
    (protectedImport?.inspection.has_recovery !== false &&
      protectedSlots.some((slot) => slot.slot === "recovery"));
  const protectedPasswordSlot = passwordSlot(protectedSlots);
  const protectedIsPasswordImport = !protectedHasRecovery && Boolean(protectedPasswordSlot);
  const protectedRewrapToVault = protectedIsPasswordImport && !protectedImport?.keepEncryptedOriginal;
  const showPasswordReminder = protectedIsPasswordImport && protectedImport?.keepEncryptedOriginal && protectedSlots.length === 1;

  return (
    <section className="kdna-real-library" data-testid="kdna-real-library-section">
      {/* Minimal Header: Title + Single Unified Primary Action (+ subtle icon-only refresh) */}
      <div className="kdna-real-header">
        <div>
          <h1>{title || t("kdnaLibrary.real.libraryTitle")}</h1>
          <p className="kdna-real-hint">{t("kdnaLibrary.real.librarySubtitle")}</p>
        </div>
        <div className="kdna-real-actions">
          <button
            type="button"
            className="kdna-real-import-primary"
            data-testid="kdna-real-import"
            onClick={() => void importAsset()}
            disabled={!active || importing}
            aria-busy={importing}
          >
            {importing ? (
              <span aria-hidden="true">
                <Spinner />
              </span>
            ) : (
              <Icon name="plus" size={14} />
            )}
            <span>{t("kdnaLibrary.real.import")}</span>
          </button>
          <button
            type="button"
            className="kdna-real-icon-btn"
            data-testid="kdna-real-refresh"
            aria-label={t("kdnaLibrary.real.refresh")}
            title={t("kdnaLibrary.real.refresh")}
            onClick={() => void load()}
            disabled={loading}
          >
            <Icon name="refresh" size={15} />
          </button>
        </div>
      </div>

      {previewEntry}

      {/* Top Featured Shelf: Soul KDNA + Built-in Bilingual Whitepaper 2.1.0 (Zero internal jargon) */}
      <div
        className="kdna-hero-shelf"
        role="region"
        aria-label={t("kdnaLibrary.real.heroShelfAria")}
        data-testid="kdna-library-hero-shelf"
      >
        {/* Soul KDNA: serene indigo cover (no lock clutter on outer card) */}
        <article className="kdna-hero-card kdna-hero-soul" data-testid="kdna-hero-soul">
          <div className="kdna-hero-top">
            <h3 className="kdna-hero-title">
              {soulAsset
                ? protectedEntry(soulAsset)
                  ? displayPersonalTitle(soulAsset, t("kdnaLibrary.real.soulAssetTitle"))
                  : soulAsset.title || t("kdnaLibrary.real.soulAssetTitle")
                : t("kdnaLibrary.real.soulAssetTitle")}
            </h3>
            {!soulStatus?.locked && soulCandidateCount > 0 && (
              <span className="kdna-hero-pill" data-testid="kdna-hero-soul-candidates">
                {t("kdnaLibrary.real.soulAssetCandidates", { count: soulCandidateCount })}
              </span>
            )}
          </div>
          <p className="kdna-hero-desc">{t("kdnaLibrary.real.soulAssetDesc")}</p>
          <div className="kdna-hero-footer">
            <span className="kdna-hero-status">{soulStatusLabel}</span>
            <button
              type="button"
              className="kdna-hero-btn is-primary"
              data-testid={needsSoulSetup ? "kdna-hero-soul-create" : "kdna-hero-soul-open"}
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
              {t(needsSoulSetup ? "kdnaLibrary.real.soulAssetCreate" : "kdnaLibrary.real.soulAssetOpen")}
            </button>
          </div>
        </article>

        {/* Built-in Bilingual KDNA Whitepaper 2.1.0 */}
        <article className="kdna-hero-card kdna-hero-whitepaper" data-testid="kdna-hero-whitepaper">
          <div className="kdna-hero-top">
            <h3 className="kdna-hero-title">
              {t("kdnaLibrary.real.whitepaperTitle")}
              <span className="kdna-hero-ver">
                {whitepaperEditions?.byLang[whitepaperLang]?.version ||
                  whitepaperEditions?.fallback.version ||
                  t("kdnaLibrary.real.whitepaperVersion")}
              </span>
            </h3>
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
          <p className="kdna-hero-desc">{t("kdnaLibrary.real.whitepaperDesc")}</p>
          {whitepaperError && (
            <p className="kdna-hero-error" role="alert">
              {whitepaperError}
            </p>
          )}
          <div className="kdna-hero-footer">
            <span className="kdna-hero-status">
              {t("kdnaLibrary.real.whitepaperBuiltInWithCount", {
                count:
                  whitepaperEditions?.byLang[whitepaperLang]?.judgmentCount ??
                  whitepaperEditions?.fallback.judgmentCount ??
                  40,
              })}
            </span>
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

      {/* Featured Official Exemplars (Whitepaper filtered out — shows only downloadable exemplars) */}
      <section className="kdna-catalog-section" data-testid="kdna-library-catalog">
        <div className="kdna-catalog-head">
          <div>
            <h3>{t("kdnaLibrary.real.exemplarsCatalogTitle")}</h3>
            <p>{t("kdnaLibrary.real.catalogSubtitle")}</p>
          </div>
          <button
            type="button"
            className="kdna-real-ghost-btn"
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
          {displayCatalogItems.map((item) => {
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
                  <div className="kdna-catalog-meta">
                    {isBuiltIn ? (
                      <span className="kdna-catalog-badge is-ready" data-testid="kdna-catalog-badge-builtin">
                        {t("kdnaLibrary.real.catalogBadgeBuiltIn")}
                      </span>
                    ) : isInstalled ? (
                      <span className="kdna-catalog-badge is-ready" data-testid="kdna-catalog-badge-downloaded">
                        {t("kdnaLibrary.real.catalogBadgeDownloaded")}
                      </span>
                    ) : (
                      <span className="kdna-catalog-domain">{formatDomainLabel(item.domain)}</span>
                    )}
                    <span className="kdna-access-chip is-open" title={t("kdnaLibrary.real.accessOpenTooltip")}>
                      {t("kdnaLibrary.real.accessOpen")}
                    </span>
                  </div>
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
        <p className="kdna-real-notice is-alert" role="alert">
          {t(`kdnaLibrary.real.importErrors.${importError}`)}
        </p>
      )}
      {actionError && (
        <p className="kdna-real-notice is-alert" role="alert" data-testid="kdna-library-action-error">
          {actionError}
        </p>
      )}

      {/* Unified "My Judgment Assets" Section — merges Open & Encrypted assets with inline Access Badges */}
      <section className="kdna-my-assets-section" data-testid="kdna-my-assets-section">
        <div className="kdna-my-assets-head">
          <h3>{t("kdnaLibrary.real.myAssetsTitle")}</h3>
        </div>

        {/* Show Search & Protection Filter ONLY when user has >= 1 asset */}
        {unifiedUserAssets.length >= 1 && (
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
            <div
              className="kdna-library-filters"
              role="group"
              aria-label={t("kdnaLibrary.filters")}
              data-testid="kdna-library-filters"
            >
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
        )}

        {loading && <p className="kdna-real-notice">{t("kdnaLibrary.real.loading")}</p>}
        {error && (
          <p className="kdna-real-notice is-alert" role="alert" data-testid="kdna-real-unreadable">
            {t("kdnaLibrary.real.unreadable")} <code>{error}</code>
          </p>
        )}

        {!loading && !error && unifiedUserAssets.length === 0 && (
          <div className="kdna-my-assets-empty" data-testid="kdna-real-empty">
            <p>{t("kdnaLibrary.real.empty")}</p>
            <div className="kdna-my-assets-empty-actions">
              {onCreate && (
                <button
                  type="button"
                  className="kdna-empty-link-btn"
                  data-testid="kdna-empty-create-btn"
                  onClick={onCreate}
                >
                  <Icon name="plus" size={13} />
                  {t("kdnaLibrary.real.emptyCreateAction")}
                </button>
              )}
              <button
                type="button"
                className="kdna-empty-link-btn"
                data-testid="kdna-empty-import-btn"
                onClick={() => void importAsset()}
                disabled={!active || importing}
              >
                <Icon name="download" size={13} />
                {t("kdnaLibrary.real.emptyImportAction")}
              </button>
            </div>
          </div>
        )}

        {!loading && !error && unifiedUserAssets.length > 0 && groupedAssets.length === 0 && (
          <p className="kdna-real-notice" data-testid="kdna-library-no-matches">
            {t("kdnaLibrary.real.noMatchingAssets")}
          </p>
        )}

        {/* Unified User Asset Cards Grid */}
        {groupedAssets.length > 0 && (
          <ul className="kdna-real-grid" data-testid="kdna-real-asset-grid">
            {groupedAssets.map((group) => {
              const preferredVersion = selectedVersions[group.assetId];
              const entry =
                group.versions.find((item) => item.version === preferredVersion) || group.versions[0];
              const accessKind = resolveAssetAccessKind(entry);
              const isProt = accessKind === "encrypted";
              const isOfficial = isOfficialAsset(entry, catalogAssetIds);
              const attrKey = `${entry.asset_id}@${entry.version}`;
              const attrOpen = !!expandedAttribution[group.assetId];
              const attrState = attributionMap[attrKey];
              const menuOpen = openMenuAssetId === group.assetId;
              const displayTitle = isProt
                ? displayPersonalTitle(entry, t("kdnaPersonal.neutralTitle"))
                : entry.title || entry.asset_id;
              return (
                <li
                  key={group.assetId}
                  className="kdna-asset-card"
                  data-testid="kdna-real-asset-card"
                  data-asset-id={group.assetId}
                  data-access-kind={accessKind}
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
                        {accessKind === "encrypted" ? (
                          <span
                            className="kdna-access-chip is-encrypted"
                            title={t("kdnaLibrary.real.accessEncryptedTooltip")}
                            data-testid="kdna-asset-access-badge"
                          >
                            <Icon name="shield" size={11} />
                            {t("kdnaLibrary.real.accessEncrypted")}
                          </span>
                        ) : accessKind === "licensed" ? (
                          <span
                            className="kdna-access-chip is-licensed"
                            title={t("kdnaLibrary.real.accessLicensedTooltip")}
                            data-testid="kdna-asset-access-badge"
                          >
                            {t("kdnaLibrary.real.accessLicensed")}
                          </span>
                        ) : (
                          <span
                            className="kdna-access-chip is-open"
                            title={t("kdnaLibrary.real.accessOpenTooltip")}
                            data-testid="kdna-asset-access-badge"
                          >
                            {t("kdnaLibrary.real.accessOpen")}
                          </span>
                        )}
                        {entry.domain && (
                          <span className="kdna-asset-tag">{formatDomainLabel(entry.domain)}</span>
                        )}
                        {isOfficial && (
                          <span className="kdna-asset-tag is-official">{t("kdnaLibrary.real.filterOfficial")}</span>
                        )}
                      </span>
                    </span>
                    <Icon name="chevronRight" size={16} className="text-muted shrink-0" />
                  </button>

                  <div className="kdna-asset-card-tools" data-testid="kdna-real-card-tools">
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
                    <div className="kdna-card-more-wrap" data-card-menu-owner={group.assetId}>
                      <button
                        type="button"
                        className={`kdna-card-action-btn kdna-card-more-btn${menuOpen ? " is-active" : ""}`}
                        aria-expanded={menuOpen}
                        aria-label={t("kdnaLibrary.real.cardMoreActions")}
                        title={t("kdnaLibrary.real.cardMoreActions")}
                        data-testid="kdna-card-more"
                        onClick={() =>
                          setOpenMenuAssetId((prev) => (prev === group.assetId ? null : group.assetId))
                        }
                      >
                        <Icon name="moreHorizontal" size={14} />
                      </button>
                      {menuOpen && (
                        <div
                          className="kdna-card-overflow-menu"
                          role="menu"
                          aria-label={t("kdnaLibrary.real.cardMoreActions")}
                          data-testid="kdna-card-more-menu"
                        >
                          <button
                            type="button"
                            role="menuitem"
                            className="kdna-card-overflow-item"
                            data-testid="kdna-real-attribution-toggle"
                            onClick={() => toggleAttribution(entry.asset_id, entry.version)}
                          >
                            <Icon name="clock" size={13} />
                            <span>{cardCopy.attributionToggle}</span>
                          </button>
                          {accessKind === "open" && !isOfficial && onProtectAsset && (
                            <button
                              type="button"
                              role="menuitem"
                              className="kdna-card-overflow-item"
                              data-testid="kdna-real-enable-protection"
                              onClick={() => {
                                setOpenMenuAssetId(null);
                                onProtectAsset(entry);
                              }}
                            >
                              <Icon name="shield" size={13} />
                              <span>{t("kdnaLibrary.real.enableProtectionAction")}</span>
                            </button>
                          )}
                          {isProt && (
                            <button
                              type="button"
                              role="menuitem"
                              className="kdna-card-overflow-item"
                              data-testid="kdna-real-recovery"
                              onClick={() => {
                                setOpenMenuAssetId(null);
                                setRecoveryTarget(entry);
                              }}
                            >
                              <Icon name="shield" size={13} />
                              <span>{t("kdnaLibrary.real.recoveryAction")}</span>
                            </button>
                          )}
                          <button
                            type="button"
                            role="menuitem"
                            className="kdna-card-overflow-item"
                            data-testid="kdna-real-export"
                            disabled={exportingKey === attrKey}
                            onClick={() => void handleExportAsset(entry)}
                          >
                            <Icon name="download" size={13} />
                            <span>{t("kdnaLibrary.real.exportAction")}</span>
                          </button>
                          <button
                            type="button"
                            role="menuitem"
                            className="kdna-card-overflow-item is-danger"
                            data-testid="kdna-real-delete"
                            onClick={() => {
                              setOpenMenuAssetId(null);
                              setActionError(null);
                              setDeleteTarget(entry);
                            }}
                          >
                            <Icon name="trash" size={13} />
                            <span>{t("kdnaLibrary.real.deleteAction")}</span>
                          </button>
                        </div>
                      )}
                    </div>
                  </div>

                  {attrOpen && (
                    <div
                      className="kdna-asset-attribution-wrap"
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
      </section>

      {/* Auto-detected Encrypted .kdna Import Unlock Modal (zero password retention) */}
      {protectedImport && (
        <div className="kdna-personal-dialog-backdrop">
          <div
            className="kdna-personal-dialog"
            role="dialog"
            aria-modal="true"
            aria-labelledby="kdna-protected-import-title"
            data-testid="kdna-protected-import-modal"
          >
            {protectedImport.result?.ok ? (
              <>
                <h2 id="kdna-protected-import-title">{t("kdnaPersonal.importSuccessTitle")}</h2>
                <p>
                  {typeof protectedImport.result.recovery_code === "string" &&
                  protectedImport.result.recovery_code
                    ? t("kdnaPersonal.importRewrapSuccessBody")
                    : t("kdnaPersonal.importSuccessBody")}
                </p>
                {typeof protectedImport.result.recovery_code === "string" &&
                  protectedImport.result.recovery_code && (
                    <div className="kdna-personal-recovery" data-testid="kdna-protected-import-recovery">
                      <strong>{t("kdnaPersonal.importRewrapRecoveryTitle")}</strong>
                      <code>{protectedImport.result.recovery_code}</code>
                      <button
                        type="button"
                        className="kdna-personal-secondary"
                        onClick={() => {
                          const rc = protectedImport.result?.recovery_code;
                          if (typeof rc !== "string" || !rc) return;
                          void navigator.clipboard
                            .writeText(rc)
                            .then(() =>
                              setProtectedImport((prev) =>
                                prev ? { ...prev, copiedRecovery: true } : null,
                              ),
                            )
                            .catch(() => {});
                        }}
                      >
                        {protectedImport.copiedRecovery
                          ? t("kdnaPersonal.recoveryCopied")
                          : t("kdnaPersonal.recoveryCopy")}
                      </button>
                    </div>
                  )}
                <div className="kdna-personal-footer-actions">
                  {protectedImport.result.entry && (
                    <button
                      type="button"
                      className="kdna-personal-primary"
                      data-testid="kdna-protected-import-open"
                      onClick={() => {
                        const importedEntry = protectedImport.result?.entry;
                        setProtectedImport(null);
                        if (importedEntry) onOpen(importedEntry);
                      }}
                    >
                      {t("kdnaPersonal.importOpen")}
                    </button>
                  )}
                  <button
                    type="button"
                    className="kdna-personal-text"
                    onClick={() => setProtectedImport(null)}
                  >
                    {t("kdnaPersonal.importDone")}
                  </button>
                </div>
              </>
            ) : (
              <form
                className="kdna-personal-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  void submitProtectedImport();
                }}
              >
                <h2 id="kdna-protected-import-title">{t("kdnaPersonal.importTitle")}</h2>
                <p className="kdna-personal-muted">
                  {protectedImport.path.split(/[\\/]/).pop()}
                </p>
                <label className="kdna-personal-field">
                  <span>
                    {t(
                      protectedIsPasswordImport
                        ? "kdnaPersonal.importPasswordLabel"
                        : "kdnaPersonal.importCodeLabel",
                    )}
                  </span>
                  <input
                    type="password"
                    value={protectedImport.code}
                    autoComplete="off"
                    spellCheck={false}
                    disabled={protectedImport.busy}
                    placeholder={t(
                      protectedIsPasswordImport
                        ? "kdnaPersonal.importPasswordPlaceholder"
                        : "kdnaPersonal.importCodePlaceholder",
                    )}
                    onChange={(event) =>
                      setProtectedImport((prev) =>
                        prev ? { ...prev, code: event.target.value, error: "" } : null,
                      )
                    }
                    data-testid="kdna-protected-import-code"
                  />
                </label>
                {protectedIsPasswordImport && (
                  <div>
                    <label className="flex min-h-6 items-center gap-t2 text-caption">
                      <input
                        type="checkbox"
                        className="shrink-0 appearance-auto accent-accent"
                        checked={protectedImport.keepEncryptedOriginal}
                        aria-describedby={showPasswordReminder ? importFormatNote : undefined}
                        disabled={protectedImport.busy}
                        onChange={(event) => {
                          const keepEncryptedOriginal = event.target.checked;
                          setProtectedImport((prev) => prev ? { ...prev, keepEncryptedOriginal, error: "" } : null);
                        }}
                      />
                      {t("kdnaPersonal.importKeepOriginal")}
                    </label>
                    {showPasswordReminder && (
                      <p id={importFormatNote} className="kdna-personal-muted">{t("kdnaPersonal.importKeepOriginalPasswordHint")}</p>
                    )}
                  </div>
                )}
                <label className="kdna-personal-field">
                  <span>{t("kdnaPersonal.labelLabel")}</span>
                  <input
                    type="text"
                    value={protectedImport.label}
                    maxLength={200}
                    disabled={protectedImport.busy}
                    onChange={(event) =>
                      setProtectedImport((prev) =>
                        prev ? { ...prev, label: event.target.value } : null,
                      )
                    }
                    data-testid="kdna-protected-import-label"
                  />
                </label>
                {protectedImport.error && (
                  <p className="kdna-personal-error" role="alert" data-testid="kdna-protected-import-error">
                    {protectedImport.error}
                  </p>
                )}
                {protectedIsPasswordImport && (
                  <p
                    className="kdna-offline-password-warning"
                    role="note"
                    data-testid="kdna-offline-password-warning"
                  >
                    <Icon name="shield" size={13} />
                    <span>{t("kdnaPersonal.offlinePasswordWarning")}</span>
                  </p>
                )}
                <div className="kdna-personal-footer-actions">
                  <button
                    type="submit"
                    className="kdna-personal-primary"
                    disabled={
                      protectedImport.busy ||
                      !protectedImport.code.trim() ||
                      (!protectedHasRecovery && !protectedIsPasswordImport)
                    }
                    data-testid="kdna-protected-import-submit"
                  >
                    {protectedImport.busy
                      ? t("kdnaPersonal.importBusy")
                      : t(
                          protectedRewrapToVault
                            ? "kdnaPersonal.importRewrapButton"
                            : "kdnaPersonal.importButton",
                        )}
                  </button>
                  <button
                    type="button"
                    className="kdna-personal-text"
                    disabled={protectedImport.busy}
                    onClick={() => setProtectedImport(null)}
                  >
                    {t("common.cancel")}
                  </button>
                </div>
              </form>
            )}
          </div>
        </div>
      )}

      {/* In-place Recovery Code Panel for Encrypted Assets */}
      {recoveryTarget && (
        <div className="kdna-personal-dialog-backdrop">
          <div className="kdna-personal-dialog">
            <KdnaPersonalRecoveryPanel
              entry={recoveryTarget}
              ownerId={ownerId}
              onClose={() => setRecoveryTarget(null)}
              onChanged={() => {
                void load();
                onLibraryMutated?.();
              }}
            />
          </div>
        </div>
      )}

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
