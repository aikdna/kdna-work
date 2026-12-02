import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { PageBack, PageTitle } from "./PageShell";
import { Icon } from "./Icon";
import { Spinner } from "./AutomationQuickstart";
import { pickAssetFile } from "../tauri";
import {
  libraryAssets,
  libraryInstall,
  libraryNativeRead,
  libraryProtectedRead,
  libraryStatus,
  type LibraryAssetEntry,
  type LibraryInstallFailure,
  type LibraryNativeRead,
  type LibraryReadSelection,
  type LibraryStatus,
  type ProtectedReadResult,
  type TaskJudgmentDetail,
} from "../api";
import {
  listTasksUsingAsset,
  type AssetTaskAttributionResult,
  type AssetTaskRerunPayload,
} from "../api/kdnaFeedback";
import { TaskJudgmentReadScope } from "./TaskJudgmentReadScope";
import {
  displayPersonalTitle,
  evidenceMismatch,
  formatPersonalTime,
  personalErrorKey,
  protectedEntry,
  recoverySlotIndex,
} from "./KdnaPersonalCopy";
import "./KdnaRealLibrary.css";
import "./KdnaPersonal.css";

type FailureKind = "unavailable" | "version" | "budget" | "rejected" | "transport" | "other";

function failureKind(result: LibraryNativeRead): FailureKind {
  if (result.error === "KDNA_CLI_UNAVAILABLE") return "unavailable";
  if (result.error === "KDNA_CLI_VERSION_MISMATCH") return "version";
  if (result.kind === "no_body_control" || result.channel === "no_body_control") return "budget";
  if (result.kind === "transport_failure" || result.channel === "transport_failure") return "transport";
  if (result.kind === "read_rejection" || result.diagnostic) return "rejected";
  return "other";
}

function failureDetail(result: LibraryNativeRead): string {
  return (
    result.error ||
    result.control_code ||
    (result.diagnostic?.code as string | undefined) ||
    result.status ||
    result.message ||
    "unknown"
  );
}

function digestA(result: LibraryNativeRead | null): string {
  const envelope = result?.envelope as Record<string, unknown> | null | undefined;
  const digests = envelope?.digests as Record<string, { observed?: string }> | undefined;
  return digests?.A?.observed || result?.asset_sha256 || "";
}

function normalizedSha256(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  return /^(?:sha256:)?([0-9a-f]{64})$/i.exec(value)?.[1].toLowerCase();
}

function savedAssetDigest(entry: LibraryAssetEntry): string | undefined {
  return normalizedSha256(entry.asset_sha256) ?? normalizedSha256(entry.sha256);
}

function originalChanged(result: LibraryNativeRead | null, expected: string | undefined): boolean {
  if (!result) return false;
  if ("code" in result && result.code === "KDNA_LIBRARY_FILE_CHANGED") return true;
  if (!expected) return false;
  return [digestA(result), result.asset_sha256, result.entry?.asset_sha256, result.entry?.sha256].some(value => {
    const observed = normalizedSha256(value);
    return observed !== undefined && observed !== expected;
  });
}

function budgetBytes(value: unknown): string {
  return typeof value === "string" && value ? value : "—";
}

function statusLabel(status: string | null | undefined, t: (key: string) => string): string {
  switch (status) {
    case "catalog_only":
      return t("kdnaLibrary.real.statusCatalog");
    case "ready":
      return t("kdnaLibrary.real.statusReady");
    case "rejected":
      return t("kdnaLibrary.real.statusRejected");
    case "not_read":
      return t("kdnaLibrary.real.statusNotRead");
    default:
      return t("kdnaLibrary.real.statusUnknown");
  }
}

function statefulText(
  value: { state?: string; value?: unknown } | undefined,
  noneLabel: string,
): string {
  if (!value || value.state === "none" || value.value == null) return noneLabel;
  if (typeof value.value === "string") return value.value;
  if (Array.isArray(value.value)) {
    return value.value
      .map((item) => (typeof item === "string" ? item : JSON.stringify(item)))
      .join("; ");
  }
  return JSON.stringify(value.value);
}

function misuseStatement(value: unknown): string {
  if (typeof value === "string") return value;
  if (value && typeof value === "object" && "statement" in value && typeof value.statement === "string"
    && value.statement.trim() && Object.keys(value).every(key => key === "id" || key === "statement")) {
    return value.statement;
  }
  return JSON.stringify(value);
}

function ReadFailure({ result }: { result: LibraryNativeRead }) {
  const { t } = useTranslation();
  const kind = failureKind(result);
  const key =
    kind === "unavailable"
      ? "failureUnavailable"
      : kind === "version"
        ? "failureVersion"
        : kind === "budget"
          ? "failureBudget"
          : kind === "rejected"
            ? "failureRejected"
            : kind === "transport"
              ? "failureTransport"
              : "failureOther";
  return (
    <div className="kdna-real-failure" data-testid="kdna-real-failure" data-failure-kind={kind} role="alert">
      <strong>{t(`kdnaLibrary.real.${key}`)}</strong>
      <code>{failureDetail(result)}</code>
      <p>{t("kdnaLibrary.real.failureHint")}</p>
      {kind === "budget" && typeof result.body_bytes === "number" && (
        <p className="kdna-real-failure-detail">body_bytes: {result.body_bytes}</p>
      )}
    </div>
  );
}

function ProtectedReadFailure({
  result,
  onRetry,
}: {
  result: ProtectedReadResult;
  onRetry?: () => void;
}) {
  const { t } = useTranslation();
  const code = result.code || result.error || "KDNA_PROTECTION_UNKNOWN";
  return (
    <div className="kdna-personal-error" data-testid="kdna-personal-read-failure" role="alert" data-code={code}>
      <p>{t(personalErrorKey(code))}</p>
      {onRetry && <button type="button" className="kdna-personal-text" onClick={onRetry}>{t("kdnaPersonal.retry")}</button>}
      <details className="kdna-personal-technical">
        <summary>{t("kdnaPersonal.technical")}</summary>
        <code>{[code, result.stage, result.field].filter(Boolean).join(" · ")}</code>
      </details>
    </div>
  );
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

export function KdnaRealLibrarySection({
  active,
  refreshKey = 0,
  title,
  onOpen,
  onRerunTask,
  onOpenLocalReader,
  openReaderTabCount = 0,
  onReturnToReader,
}: {
  active: boolean;
  refreshKey?: number;
  title?: string;
  onOpen: (entry: LibraryAssetEntry) => void;
  onRerunTask?: (payload: AssetTaskRerunPayload) => void;
  onOpenLocalReader?: () => void;
  openReaderTabCount?: number;
  onReturnToReader?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const cardCopy = getLibraryCardCopy(i18n.resolvedLanguage || i18n.language || "zh");
  const [status, setStatus] = useState<LibraryStatus | null>(null);
  const [assets, setAssets] = useState<LibraryAssetEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState<LibraryInstallFailure | "picker" | null>(null);
  const [selectedVersions, setSelectedVersions] = useState<Record<string, string>>({});
  const [expandedAttribution, setExpandedAttribution] = useState<Record<string, boolean>>({});
  const [attributionMap, setAttributionMap] = useState<Record<string, AttributionEntryState>>({});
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
    if (!active) {
      setImporting(false);
      setImportError(null);
    }
    return () => { importRequest.current = null; };
  }, [active]);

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
      if (result.ok) onOpen(result.entry);
      else setImportError(result.reason);
    } catch {
      if (current()) setImportError(chosen ? "unavailable" : "picker");
    } finally {
      if (current()) {
        importRequest.current = null;
        setImporting(false);
      }
    }
  };

  const visibleAssets = useMemo(
    () => assets.filter((entry) => !protectedEntry(entry) || entry.visibility === "visible"),
    [assets],
  );
  const groupedAssets = useMemo(() => groupAssetsById(visibleAssets), [visibleAssets]);

  return (
    <section className="kdna-real-library" data-testid="kdna-real-library-section">
      <div className="kdna-real-header">
        <div>
          <h2>{title || t("kdnaLibrary.real.sectionTitle")}</h2>
          <p className="kdna-real-hint">{t("kdnaLibrary.real.sectionHint")}</p>
        </div>
        <div className="kdna-real-actions">
          {openReaderTabCount > 0 && onReturnToReader && (
            <button type="button" className="kdna-real-refresh" data-testid="kdna-return-to-reader" onClick={onReturnToReader}>
              {t("kdnaReader.returnToReader", { count: openReaderTabCount })}
            </button>
          )}
          {onOpenLocalReader && (
            <button type="button" className="kdna-real-refresh" data-testid="kdna-open-local-reader" onClick={onOpenLocalReader}>
              {t("kdnaReader.openLocal")}
            </button>
          )}
          <button type="button" className="kdna-real-refresh kdna-real-import" data-testid="kdna-real-import"
            onClick={() => void importAsset()} disabled={!active || importing} aria-busy={importing}>
            {importing && <span aria-hidden="true"><Spinner /></span>}
            {t("kdnaLibrary.real.import")}
          </button>
          <button type="button" className="kdna-real-refresh" data-testid="kdna-real-refresh" onClick={() => void load()} disabled={loading}>
            {t("kdnaLibrary.real.refresh")}
          </button>
        </div>
      </div>

      <details className="kdna-real-import-path">
        <summary>{t("kdnaLibrary.real.importFromPath")}</summary>
        <form onSubmit={(event) => {
          event.preventDefault();
          const path = new FormData(event.currentTarget).get("asset");
          if (typeof path === "string" && path.trim()) void importAsset(path.trim());
        }}>
          <label>
            <span>{t("kdnaLibrary.real.importPathLabel")}</span>
            <input name="asset" type="text" required autoComplete="off" spellCheck={false} />
          </label>
          <button type="submit" className="kdna-real-refresh" disabled={!active || importing}>
            {importing && <span aria-hidden="true"><Spinner /></span>}
            {t("kdnaLibrary.real.importPathAction")}
          </button>
        </form>
      </details>
      {importError && <p className="kdna-real-notice" role="alert">{t(`kdnaLibrary.real.importErrors.${importError}`)}</p>}

      {status && (
        <p className="kdna-real-meta" data-testid="kdna-real-status">
          <span>{t("kdnaLibrary.real.root")}: <code>{status.root}</code></span>
          <span>{t("kdnaLibrary.real.indexHealth")}: <code>{status.index_health}</code></span>
          <span>{t("kdnaLibrary.real.count", { count: status.asset_count ?? assets.length })}</span>
        </p>
      )}

      {loading && <p className="kdna-real-notice">{t("kdnaLibrary.real.loading")}</p>}
      {error && <p className="kdna-real-notice" role="alert" data-testid="kdna-real-unreadable">{t("kdnaLibrary.real.unreadable")} <code>{error}</code></p>}
      {!loading && !error && visibleAssets.length === 0 && (
        <p className="kdna-real-notice" data-testid="kdna-real-empty">
          {assets.some(protectedEntry) ? t("kdnaPersonal.noOtherRealAssets") : t("kdnaLibrary.real.empty")}
        </p>
      )}

      {groupedAssets.length > 0 && (
        <ul className="kdna-real-list">
          {groupedAssets.map((group) => {
            const preferredVersion = selectedVersions[group.assetId];
            const entry =
              group.versions.find((item) => item.version === preferredVersion) || group.versions[0];
            const attrKey = `${entry.asset_id}@${entry.version}`;
            const attrOpen = !!expandedAttribution[group.assetId];
            const attrState = attributionMap[attrKey];
            return (
              <li key={group.assetId} data-testid="kdna-real-asset-card" data-asset-id={group.assetId}>
                <button
                  type="button"
                  className="kdna-real-row"
                  data-testid="kdna-real-asset-row"
                  data-status={entry.read_status || "not_read"}
                  data-protected={String(protectedEntry(entry))}
                  onClick={() => onOpen(entry)}
                >
                  <span className="kdna-real-row-main">
                    <strong>{protectedEntry(entry) ? displayPersonalTitle(entry, t("kdnaPersonal.neutralTitle")) : (entry.title || entry.asset_id)}</strong>
                    <small>{entry.asset_id} · {entry.version}{protectedEntry(entry) ? ` · ${t("kdnaPersonal.sectionTitle")}` : ""}</small>
                  </span>
                  <span className="kdna-real-row-meta" title={entry.read_status || "not_read"}>
                    {protectedEntry(entry) && <Icon name="shield" size={14} />}
                    <code>{statusLabel(entry.read_status, t)}</code>
                    {!protectedEntry(entry) && <code>{(entry.asset_sha256 || entry.sha256 || "").slice(0, 19)}…</code>}
                  </span>
                </button>
                <div
                  className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-caption text-muted"
                  data-testid="kdna-real-card-tools"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    {group.versions.length > 1 && (
                      <span className="inline-flex items-center gap-2" data-testid="kdna-real-version-switcher">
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
                  <button
                    type="button"
                    className="kdna-real-refresh"
                    aria-expanded={attrOpen}
                    data-testid="kdna-real-attribution-toggle"
                    onClick={() => toggleAttribution(entry.asset_id, entry.version)}
                  >
                    {cardCopy.attributionToggle}
                  </button>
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
                      <p className="text-muted" role="alert">{cardCopy.attributionError}</p>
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
                          <p className="text-muted" data-testid="kdna-real-attribution-empty">{cardCopy.attributionEmpty}</p>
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
  );
}

type SemanticRef = { kind?: string; id?: string };
type StatefulField = { state?: string; value?: unknown };
type ClosureNode = {
  role?: string;
  target?: SemanticRef;
  owner_judgment_id?: string | null;
  value?: {
    form?: string;
    formation_rule?: { statement?: string };
    focus?: string;
    subject?: { statement?: string };
    scope?: { statement?: string };
    core_expression?: { statement?: string };
    result?: { value?: { value?: string } };
    value?: { value?: string };
    boundaries?: StatefulField;
    exceptions?: StatefulField;
    misuse?: StatefulField;
    owner_ref?: SemanticRef;
    expression?: { statement?: string };
    role?: string;
    statement?: string;
    identity?: string;
    digest?: string;
    source_ref?: string;
    target_kind?: string;
    target_ref?: string;
  };
};

// Roles the reader understands. Anything else is counted and shown, never
// silently treated as a result body.
const KNOWN_ROLES = new Set([
  "asset_declaration",
  "actor",
  "judgment",
  "result_contract",
  "result",
  "method_component",
  "reference",
  "relationship",
  "source",
  "source_use",
  "boundary",
  "exception",
  "condition",
]);

type Restriction = {
  id: string;
  statement: string;
  applies_to?: { kind?: string; judgment_refs?: string[] };
  exception_refs?: string[];
  boundary_ref?: string;
  when?: SemanticRef;
  effect?: { kind?: string; replacement?: Restriction };
};

function declaredRestrictions(field?: StatefulField): Restriction[] {
  if (field?.state !== "provided" || !Array.isArray(field.value)) return [];
  return field.value.filter((item): item is Restriction => item !== null && typeof item === "object"
    && typeof item.id === "string" && !!item.id && typeof item.statement === "string" && !!item.statement.trim());
}

function appliesToJudgment(item: Restriction, judgmentId: string): boolean {
  const applies = item.applies_to;
  return !applies || applies.kind === "asset" || (applies.kind === "judgments"
    && Array.isArray(applies.judgment_refs) && applies.judgment_refs.includes(judgmentId));
}

function restrictionsFor(judgment: ClosureNode | null, nodes: ClosureNode[], judgmentId: string) {
  const boundaries = declaredRestrictions(judgment?.value?.boundaries);
  const exceptions = declaredRestrictions(judgment?.value?.exceptions);
  const attached = new Set<string>();
  const rows = boundaries.filter(boundary => appliesToJudgment(boundary, judgmentId)).map(boundary => {
    const refs = new Set(Array.isArray(boundary.exception_refs) ? boundary.exception_refs : []);
    const caveats = [...refs].map(id => {
      const matches = exceptions.filter(exception => exception.id === id);
      const exception = matches.length === 1 ? matches[0] : undefined;
      if (!exception || exception.boundary_ref !== boundary.id || !appliesToJudgment(exception, judgmentId)) return { id };
      attached.add(id);
      // Read's top-level node owner is the asset for conditions. The condition body
      // names its semantic owner, which must be this exact exception.
      const when = exception.when;
      const conditions = when?.kind === "condition" && when.id ? nodes.filter(node => node.role === "condition"
        && node.target?.kind === "condition" && node.target.id === when.id) : [];
      const condition = conditions.length === 1 ? conditions[0].value : undefined;
      if (condition?.owner_ref?.kind !== "exception" || condition.owner_ref.id !== exception.id
          || typeof condition.expression?.statement !== "string" || !condition.expression.statement.trim()) return { id };
      const replacement = exception.effect?.kind === "replace_limit" ? exception.effect.replacement : undefined;
      const waive = exception.effect?.kind === "waive";
      if (!waive && (!replacement || typeof replacement.statement !== "string" || !replacement.statement.trim()
          || !appliesToJudgment(replacement, judgmentId))) return { id };
      const trigger = condition.expression.statement;
      return { id, trigger, replacement: replacement?.statement, waive,
        description: exception.statement !== trigger && exception.statement !== replacement?.statement ? exception.statement : "" };
    });
    return { id: boundary.id, statement: boundary.statement, caveats };
  });
  return { rows, hasBoundaries: boundaries.length > 0, hasExceptions: exceptions.length > 0,
    unlinked: exceptions.some(exception => appliesToJudgment(exception, judgmentId) && !attached.has(exception.id)) };
}

function selectedView(result: LibraryNativeRead | null, judgmentId: string | null) {
  if (!result?.ok || !judgmentId) return null;
  const content = ((result.envelope as Record<string, unknown> | null | undefined)?.content || {}) as {
    closure?: ClosureNode[];
  };
  const nodes = Array.isArray(content.closure) ? content.closure : [];
  // Exact target matching only: a multi-judgment closure must never show
  // another judgment's or result's body.
  const judgment =
    nodes.find((node) => node.role === "judgment" && node.target?.id === judgmentId) || null;
  const resultNode =
    nodes.find((node) => node.role === "result" && node.target?.id === judgmentId) || null;
  const methods = nodes.filter(
    (node) => node.role === "method_component" && node.owner_judgment_id === judgmentId,
  );
  const sourceIds = new Set(nodes.filter(node => node.role === "source_use"
    && node.value?.target_kind === "judgment" && node.value.target_ref === judgmentId).map(node => node.value?.source_ref));
  const sources = nodes.filter(node => node.role === "source" && node.target?.id
    && sourceIds.has(node.target.id) && node.value?.identity);
  const unknownRoles = Array.from(
    new Set(
      nodes
        .map((node) => node.role)
        .filter((role): role is string => typeof role === "string" && role.length > 0 && !KNOWN_ROLES.has(role)),
    ),
  );
  return { judgment, resultNode, methods, sources, unknownRoles, restrictions: restrictionsFor(judgment, nodes, judgmentId) };
}

type UnlockCredential =
  | { kind: "device" }
  | { kind: "recovery"; code: string; slot_index: number | null };

type ReaderProps = {
  entry: LibraryAssetEntry;
  onBack: () => void;
  onRequestRevision?: () => void;
  initialSelection?: LibraryReadSelection;
  taskJudgment?: TaskJudgmentDetail;
  hideChrome?: boolean;
};

function visibleCatalog(entry: LibraryAssetEntry, catalog: LibraryNativeRead["catalog"], selection?: LibraryReadSelection) {
  const rows = catalog || [];
  if (!selection) return rows;
  const ids = selection.judgment_ids;
  if (selection.asset_id !== entry.asset_id || selection.asset_version !== entry.version
      || !Array.isArray(ids) || !ids.length || ids.some(id => typeof id !== "string" || !id || id.includes(",") || id.includes("\0"))
      || new Set(ids).size !== ids.length) return null;
  const matched: typeof rows = [];
  for (const id of ids) {
    const candidates = rows.filter(row => row.judgment_id === id);
    if (candidates.length !== 1) return null;
    matched.push(candidates[0]);
  }
  return matched;
}

export function KdnaRealReader(props: ReaderProps) {
  const { entry, initialSelection } = props;
  const key = JSON.stringify([entry.asset_id, entry.version, protectedEntry(entry), initialSelection?.asset_id,
    initialSelection?.asset_version, initialSelection?.judgment_ids, initialSelection && savedAssetDigest(entry)]);
  return <KdnaRealReaderPage key={key} {...props} />;
}

function KdnaRealReaderPage({ entry, onBack, onRequestRevision, initialSelection, taskJudgment, hideChrome }: ReaderProps) {
  const { t, i18n } = useTranslation();
  const isProtected = entry.protected === true || entry.requires_decryption === true;
  const [catalog, setCatalog] = useState<LibraryNativeRead | null>(null);
  const [selected, setSelected] = useState<LibraryNativeRead | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [credential, setCredential] = useState<UnlockCredential | null>(null);
  const [unlockCode, setUnlockCode] = useState("");
  const [unlockSlot, setUnlockSlot] = useState<number | null>(null);
  const [showCode, setShowCode] = useState(!entry.protection?.key_ref);
  const [protectedError, setProtectedError] = useState<ProtectedReadResult | null>(null);
  const [lastRead, setLastRead] = useState(entry.protection?.last_read || null);
  const initialReadStarted = useRef(false);
  const slots = entry.protection?.slots;
  const recoveryIndex = recoverySlotIndex(slots, entry.protection?.recovery_slot_index);
  const staleEvidence = evidenceMismatch(entry);
  const title = isProtected ? displayPersonalTitle(entry, t("kdnaPersonal.neutralTitle")) : entry.title || entry.asset_id;

  const readParams = useCallback((mode: "catalog" | "exact_selection", judgmentId?: string) => {
    if (!isProtected) {
      return {
        asset_id: entry.asset_id,
        version: entry.version,
        mode,
        budget: 1_000_000,
        ...(mode === "exact_selection" && judgmentId ? {
          selection: {
            asset_id: entry.asset_id,
            asset_version: entry.version,
            judgment_ids: [judgmentId],
          },
        } : {}),
      };
    }
    return {
      asset_id: entry.asset_id,
      version: entry.version,
      mode,
      budget: 1_000_000,
      ...(mode === "exact_selection" && judgmentId ? {
        selection: {
          asset_id: entry.asset_id,
          asset_version: entry.version,
          judgment_ids: [judgmentId],
        },
      } : {}),
      ...(credential?.kind === "recovery" ? {
        recovery_code: credential.code,
        ...(credential.slot_index === null ? {} : { slot_index: credential.slot_index }),
      } : {}),
    };
  }, [credential, entry.asset_id, entry.version, isProtected]);

  const loadCatalog = useCallback(async () => {
    if (isProtected && !credential) {
      setBusy(false);
      return;
    }
    setBusy(true);
    try {
      const result = isProtected
        ? await libraryProtectedRead(readParams("catalog") as Parameters<typeof libraryProtectedRead>[0])
        : await libraryNativeRead(readParams("catalog"));
      setCatalog(result);
      if (isProtected) {
        const protectedResult = result as ProtectedReadResult;
        setProtectedError(protectedResult.ok ? null : protectedResult);
        if (protectedResult.ok && protectedResult.last_read) setLastRead(protectedResult.last_read);
      }
    } finally {
      setBusy(false);
    }
  }, [credential, isProtected, readParams]);

  useEffect(() => {
    if (!isProtected) void loadCatalog();
  }, [isProtected, loadCatalog]);

  const unlock = async (next: UnlockCredential) => {
    if (busy) return;
    setBusy(true);
    setProtectedError(null);
    try {
      const result = await libraryProtectedRead({
        asset_id: entry.asset_id,
        version: entry.version,
        mode: "catalog",
        budget: 1_000_000,
        ...(next.kind === "recovery" ? {
          recovery_code: next.code,
          ...(next.slot_index === null ? {} : { slot_index: next.slot_index }),
        } : {}),
      });
      if (!result.ok) {
        setProtectedError(result);
        if (next.kind === "device" && (
          result.code === "KDNA_PROTECTION_KEY_MISSING"
          || result.code === "KDNA_PROTECTION_DEVICE_KEY_REQUIRED"
          || result.code === "KDNA_PROTECTION_KEYCHAIN_FAILED"
          || result.code === "KDNA_PROTECTION_CREDENTIAL_REQUIRED"
        )) setShowCode(true);
        return;
      }
      setCredential(next);
      setCatalog(result);
      setProtectedError(null);
      if (result.last_read) setLastRead(result.last_read);
    } catch {
      setProtectedError({ ok: false, code: "KDNA_PROTECTION_UNKNOWN", error: "network" } as ProtectedReadResult);
    } finally {
      setBusy(false);
    }
  };

  const select = useCallback(async (judgmentId: string) => {
    setBusy(true);
    setActiveId(judgmentId);
    setSelected(null);
    try {
      const result = isProtected
        ? await libraryProtectedRead(readParams("exact_selection", judgmentId) as Parameters<typeof libraryProtectedRead>[0])
        : await libraryNativeRead(readParams("exact_selection", judgmentId));
      setSelected(result);
      if (isProtected) {
        const protectedResult = result as ProtectedReadResult;
        if (!protectedResult.ok) setProtectedError(protectedResult);
        if (protectedResult.ok && protectedResult.last_read) setLastRead(protectedResult.last_read);
      }
    } catch {
      setSelected({ ok: false, kind: "transport_failure", error: "network" });
    } finally {
      setBusy(false);
    }
  }, [isProtected, readParams]);

  const expectedDigest = savedAssetDigest(entry);
  const changedCatalog = !!initialSelection && originalChanged(catalog, expectedDigest);
  const changedOriginal = changedCatalog || (!!initialSelection && originalChanged(selected, expectedDigest));
  const catalogRows = visibleCatalog(entry, catalog?.catalog, initialSelection);
  const openingJudgment = initialSelection && !changedCatalog ? catalogRows?.[0]?.judgment_id : undefined;
  useEffect(() => {
    if (!catalog?.ok || !openingJudgment || busy || initialReadStarted.current) return;
    initialReadStarted.current = true;
    void select(openingJudgment);
  }, [busy, catalog?.ok, openingJudgment, select]);

  const back = () => {
    setUnlockCode("");
    setCredential(null);
    onBack();
  };

  const view = selectedView(changedOriginal ? null : selected, activeId);
  const judgmentValue = view?.judgment?.value;
  const judgmentStatement =
    judgmentValue?.subject?.statement || judgmentValue?.core_expression?.statement || "";
  const scopeStatement = judgmentValue?.scope?.statement || "";
  const resultBody =
    view?.resultNode?.value?.value?.value ||
    view?.judgment?.value?.result?.value?.value ||
    "";
  const ruleBody = judgmentValue?.form === "rule" ? judgmentValue.formation_rule?.statement : undefined;
  const boundaries = statefulText(
    judgmentValue?.boundaries,
    t("kdnaLibrary.real.noneDeclared"),
  );
  const exceptions = statefulText(
    judgmentValue?.exceptions,
    t("kdnaLibrary.real.noneDeclared"),
  );
  const restrictions = view?.restrictions;
  const misuse = judgmentValue?.misuse;
  const misuseExamples = misuse?.state !== "none" && Array.isArray(misuse?.value) && misuse.value.length ? misuse.value : null;
  const closureContent = ((selected?.envelope as Record<string, unknown> | null | undefined)?.content || {}) as {
    closure?: unknown[];
  };
  const closureCount = Array.isArray(closureContent.closure) ? closureContent.closure.length : 0;
  const assetSha = digestA(catalog) || entry.asset_sha256 || entry.sha256 || "";
  const tupleRead = catalog?.tuple?.read || entry.tuple?.read || "";
  const identityReady = catalog?.ok === true && !changedOriginal;
  const displayStatus =
    (selected?.ok ? selected.status : null) || catalog?.status || entry.read_status;
  const slotReady = recoveryIndex !== null || unlockSlot !== null || !slots?.length;

  if (isProtected && !credential) {
    return (
      <div className="kdna-real-reader" data-testid="kdna-real-reader" data-locked="true">
        {!hideChrome && <PageBack label={t(initialSelection ? "common.back" : "kdnaLibrary.real.back")} onClick={back} testId="kdna-real-back" />}
        {!hideChrome && <PageTitle>{title}</PageTitle>}
        <p className="kdna-personal-boundary">{t("kdnaPersonal.boundaryLocked")}</p>
        {staleEvidence && (
          <p className="kdna-personal-pending" data-testid="kdna-personal-reader-stale">
            <strong>{t("kdnaPersonal.evidenceMismatch")}</strong>
            <span>{t("kdnaPersonal.evidenceMismatchHint")}</span>
          </p>
        )}
        <section className="kdna-personal-recovery kdna-personal-unlock" data-testid="kdna-personal-unlock">
          <div className="kdna-personal-recovery-heading">
            <span className="kdna-personal-lock" aria-hidden="true"><Icon name="shield" size={20} /></span>
            <div>
              <h2>{t("kdnaPersonal.unlockTitle")}</h2>
              <p className="kdna-personal-boundary">{t("kdnaPersonal.unlockIntro")}</p>
            </div>
          </div>
          {entry.protection?.key_ref && (
            <button type="button" className="kdna-personal-primary" disabled={busy} onClick={() => void unlock({ kind: "device" })} data-testid="kdna-personal-device-unlock">
              {t("kdnaPersonal.deviceUnlock")}
            </button>
          )}
          {showCode ? (
            <form className="kdna-personal-form" onSubmit={(event) => { event.preventDefault(); if (!unlockCode.trim() || !slotReady) return; void unlock({ kind: "recovery", code: unlockCode.trim(), slot_index: recoveryIndex ?? unlockSlot }); }}>
              {recoveryIndex === null && !!slots?.length && (
                <label className="kdna-personal-field">
                  <span>{t("kdnaPersonal.slotLabel")}</span>
                  <select value={unlockSlot ?? ""} onChange={(event) => setUnlockSlot(Number(event.target.value))} data-testid="kdna-personal-unlock-slot">
                    <option value="" disabled>{t("kdnaPersonal.slotHint")}</option>
                    {slots.map((row) => <option key={row.index} value={row.index}>#{row.index} · {row.slot} · {row.kdf_profile}</option>)}
                  </select>
                </label>
              )}
              {recoveryIndex !== null && (
                <p className="kdna-personal-slot-note">{t("kdnaPersonal.slotLabel")}: <code>{slots?.[recoveryIndex]?.slot || "recovery"} · #{recoveryIndex}</code></p>
              )}
              <label className="kdna-personal-field">
                <span>{t("kdnaPersonal.codeLabel")}</span>
                <input type="password" autoComplete="off" spellCheck={false} value={unlockCode} onChange={(event) => setUnlockCode(event.target.value)} placeholder={t("kdnaPersonal.codePlaceholder")} data-testid="kdna-personal-unlock-code" />
              </label>
              <button type="submit" className="kdna-personal-primary" disabled={busy || !unlockCode.trim() || !slotReady} data-testid="kdna-personal-unlock-submit">
                {busy ? t("kdnaPersonal.unlocking") : t("kdnaPersonal.unlockButton")}
              </button>
            </form>
          ) : (
            <button type="button" className="kdna-personal-text" onClick={() => setShowCode(true)} data-testid="kdna-personal-use-code">{t("kdnaPersonal.recoveryUnlock")}</button>
          )}
          {protectedError && <ProtectedReadFailure result={protectedError} onRetry={() => setProtectedError(null)} />}
          {busy && <p className="kdna-personal-muted" role="status">{t("kdnaPersonal.unlocking")}</p>}
        </section>
      </div>
    );
  }

  return (
    <div className="kdna-real-reader" data-testid="kdna-real-reader">
      {!hideChrome && <PageBack label={t(initialSelection ? "common.back" : "kdnaLibrary.real.back")} onClick={back} testId="kdna-real-back" />}
      {!hideChrome && <PageTitle>{title}</PageTitle>}
      {taskJudgment && <TaskJudgmentReadScope judgment={taskJudgment} catalog={changedCatalog ? null : catalog} />}
      {isProtected && <p className="kdna-personal-boundary" data-testid="kdna-personal-reader-boundary">{t("kdnaPersonal.boundaryLocked")}</p>}
      {isProtected && staleEvidence && (
        <p className="kdna-personal-pending" data-testid="kdna-personal-reader-stale">
          <strong>{t("kdnaPersonal.evidenceMismatch")}</strong>
          <span>{t("kdnaPersonal.evidenceMismatchHint")}</span>
        </p>
      )}

      {changedOriginal && <p className="kdna-real-failure" data-testid="kdna-real-original-mismatch" role="alert">
        {t("kdnaLibrary.real.savedOriginalChanged")}
      </p>}
      {!changedOriginal && catalog && !catalog.ok && (isProtected
        ? <ProtectedReadFailure result={catalog as ProtectedReadResult} onRetry={() => void loadCatalog()} />
        : <ReadFailure result={catalog} />)}
      {!catalog && busy && <p className="kdna-real-notice">{t("kdnaLibrary.real.loading")}</p>}

      {identityReady && (
        <p className="kdna-real-compact" data-testid="kdna-real-compact">
          <code>{catalog?.asset?.asset_id || entry.asset_id}</code>
          <span> · v{catalog?.asset?.asset_version || entry.version} · </span>
          <span>{statusLabel(displayStatus, t)}</span>
        </p>
      )}

      {identityReady && (
        <details className="kdna-real-technical" data-testid="kdna-real-technical">
          <summary>{t("kdnaLibrary.real.technical")}</summary>
          <section className="kdna-real-identity" data-testid="kdna-real-identity">
            <dl>
              <div><dt>{t("kdnaLibrary.real.assetId")}</dt><dd><code>{catalog?.asset?.asset_id || entry.asset_id}</code></dd></div>
              <div><dt>{t("kdnaLibrary.real.version")}</dt><dd><code>{catalog?.asset?.asset_version || entry.version}</code></dd></div>
              <div><dt>{t("kdnaLibrary.real.assetSha")}</dt><dd><code data-testid="kdna-real-asset-sha">{assetSha}</code></dd></div>
              <div><dt>{t("kdnaLibrary.real.snapshot")}</dt><dd><code>{catalog?.snapshot_id || "—"}</code></dd></div>
              <div><dt>{t("kdnaLibrary.real.tuple")}</dt><dd><code>{tupleRead || "—"}</code></dd></div>
              <div><dt>{t("kdnaLibrary.real.channel")}</dt><dd><code>{catalog?.channel || "—"}</code></dd></div>
              <div><dt>{t("kdnaLibrary.real.status")}</dt><dd><code>{catalog?.status || "—"}</code></dd></div>
              <div>
                <dt>{t("kdnaLibrary.real.budget")}</dt>
                <dd><code>{budgetBytes(catalog?.budget?.required_bytes)} / {budgetBytes(catalog?.budget?.actual_bytes)}</code></dd>
              </div>
              <div><dt>{t("kdnaLibrary.real.diagnostics")}</dt><dd><code>{Array.isArray(catalog?.diagnostics) && catalog.diagnostics.length ? catalog.diagnostics.length : "0"}</code></dd></div>
              {isProtected && lastRead?.at && (
                <div>
                  <dt>{t("kdnaPersonal.lastRead")}</dt>
                  <dd>
                    {formatPersonalTime(lastRead.at, i18n.language)}
                    {" · "}
                    {lastRead.slot_index === recoveryIndex ? t("kdnaPersonal.readByRecovery") : t("kdnaPersonal.readByDevice")}
                  </dd>
                </div>
              )}
              {isProtected && lastRead?.receipt_id && (
                <div><dt>{t("kdnaPersonal.receipt")}</dt><dd><code>{lastRead.receipt_id}</code></dd></div>
              )}
              {isProtected && lastRead?.snapshot_id && (
                <div><dt>{t("kdnaPersonal.snapshot")}</dt><dd><code>{lastRead.snapshot_id}</code></dd></div>
              )}
            </dl>
          </section>
        </details>
      )}

      {!changedOriginal && selected && !selected.ok && (isProtected
        ? <ProtectedReadFailure result={selected as ProtectedReadResult} onRetry={() => { if (activeId) void select(activeId); }} />
        : <ReadFailure result={selected} />)}
      {!changedOriginal && selected?.ok && (
        <section className="kdna-real-selected" data-testid="kdna-real-selected">
          <h2>{t("kdnaLibrary.real.selectedTitle")}</h2>
          <p className="kdna-real-meta">
            <span><code>{activeId}</code></span>
            <span>{t("kdnaLibrary.real.snapshot")}: <code>{selected.snapshot_id || "—"}</code></span>
            <span>{t("kdnaLibrary.real.closure")}: <code>{closureCount}</code></span>
          </p>
          <dl>
            <div>
              <dt>{t(!resultBody && ruleBody ? "kdnaLibrary.real.formationRule" : "kdnaLibrary.real.result")}</dt>
              <dd>
                {resultBody ? (
                  <span data-testid="kdna-real-result">{resultBody}</span>
                ) : ruleBody ? (
                  <span data-testid="kdna-real-rule">{ruleBody}</span>
                ) : (
                  <span data-testid="kdna-real-result-unavailable">{t("kdnaLibrary.real.resultUnavailable")}</span>
                )}
              </dd>
            </div>
            {judgmentValue?.focus && (
              <div><dt>{t("kdnaLibrary.real.focus")}</dt><dd>{judgmentValue.focus}</dd></div>
            )}
            {judgmentStatement && (
              <div><dt>{t("kdnaLibrary.real.statement")}</dt><dd>{judgmentStatement}</dd></div>
            )}
            {scopeStatement && (
              <div><dt>{t("kdnaLibrary.real.scope")}</dt><dd className="whitespace-pre-line">{scopeStatement}</dd></div>
            )}
            {!!view?.sources.length && <div>
              <dt>{t("kdnaLibrary.real.sources")}</dt>
              <dd data-testid="kdna-real-sources">
                <ul className="space-y-t1">
                  {view.sources.map(source => <li key={source.target?.id}>
                    <span>{source.value?.identity}</span>
                    {source.value?.digest && <code className="block break-all text-muted">{source.value.digest}</code>}
                  </li>)}
                </ul>
              </dd>
            </div>}
            <div>
              <dt>{t("kdnaLibrary.real.boundaries")}</dt>
              <dd data-testid="kdna-real-boundaries">
                {restrictions?.rows.length ? <ul className="kdna-real-limits">
                  {restrictions.rows.map(boundary => <li key={boundary.id}>
                    <span>{boundary.statement}</span>
                    {boundary.caveats.map(exception => exception.trigger ? (
                      <dl key={exception.id} className="kdna-real-linked-exception" data-testid="kdna-real-linked-exception">
                        <div><dt>{t("kdnaLibrary.real.exceptionCondition")}</dt><dd>{exception.trigger}</dd></div>
                        <div><dt>{t(exception.waive ? "kdnaLibrary.real.exceptionEffect" : "kdnaLibrary.real.replacementLimit")}</dt>
                          <dd>{exception.waive ? t("kdnaLibrary.real.waivedLimit") : exception.replacement}</dd></div>
                        {exception.description && <div><dt>{t("kdnaLibrary.real.exceptions")}</dt><dd>{exception.description}</dd></div>}
                      </dl>
                    ) : <p key={exception.id} className="kdna-real-notice">{t("kdnaLibrary.real.exceptionUnavailable")}</p>)}
                  </li>)}
                </ul> : restrictions?.hasBoundaries ? t("kdnaLibrary.real.noneDeclared") : boundaries}
              </dd>
            </div>
            {(!restrictions?.hasExceptions || restrictions.unlinked) && (
              <div><dt>{t("kdnaLibrary.real.exceptions")}</dt><dd data-testid="kdna-real-exceptions">
                {restrictions?.unlinked ? t("kdnaLibrary.real.exceptionUnavailable") : exceptions}
              </dd></div>
            )}
            <div>
              <dt>{t("kdnaLibrary.real.misuse")}</dt>
              <dd data-testid="kdna-real-misuse">
                {misuseExamples ? <ul className="kdna-real-limits">
                  {misuseExamples.map((item, index) => <li key={index}>{misuseStatement(item)}</li>)}
                </ul> : statefulText(misuse, t("kdnaLibrary.real.noneDeclared"))}
              </dd>
            </div>
            {view && view.methods.length > 0 && (
              <div>
                <dt>{t("kdnaLibrary.real.methods")}</dt>
                <dd>
                  <ul className="kdna-real-methods">
                    {view.methods.map((method, index) => (
                      <li key={`${method.target?.id || "method"}-${index}`} data-testid="kdna-real-method">
                        {method.value?.role ? <strong>{method.value.role}: </strong> : null}
                        {method.value?.statement || "—"}
                      </li>
                    ))}
                  </ul>
                </dd>
              </div>
            )}
          </dl>
          {view && view.unknownRoles.length > 0 && (
            <p className="kdna-real-notice" data-testid="kdna-real-unknown">
              {t("kdnaLibrary.real.unknownNodes", {
                count: view.unknownRoles.length,
                roles: view.unknownRoles.join(", "),
              })}
            </p>
          )}
          {!view?.judgment && !resultBody && (
            <p className="kdna-real-notice">{t("kdnaLibrary.real.noBody")}</p>
          )}
        </section>
      )}

      {identityReady && (
        <section className="kdna-real-catalog" data-testid="kdna-real-catalog">
          <h2>{t(initialSelection ? "kdnaLibrary.real.savedSelectionTitle" : "kdnaLibrary.real.catalogTitle")}</h2>
          {catalogRows === null ? <p className="kdna-real-notice" role="alert">{t("kdnaLibrary.real.savedSelectionUnavailable")}</p> : <>
            <p className="kdna-real-hint">{t("kdnaLibrary.real.catalogHint")}</p>
            <ul>{catalogRows.map((row) => (
              <li key={row.judgment_id}>
                <button
                  type="button"
                  className={activeId === row.judgment_id ? "kdna-real-catalog-row is-active" : "kdna-real-catalog-row"}
                  data-testid="kdna-real-catalog-row"
                  onClick={() => void select(row.judgment_id)}
                  aria-pressed={activeId === row.judgment_id}
                  disabled={busy}
                >
                  <span>{row.focus || row.judgment_id}</span>
                  <code>{row.judgment_id}</code>
                </button>
              </li>
            ))}</ul>
          </>}
        </section>
      )}

      {isProtected && (
        <section className="kdna-personal-reader-actions" data-testid="kdna-personal-reader-actions">
          {onRequestRevision ? (
            <button type="button" className="kdna-personal-secondary" onClick={onRequestRevision} data-testid="kdna-personal-revise-open">
              {t("kdnaPersonal.reviseAction")}<Icon name="pencil" size={15} />
            </button>
          ) : (
            <p className="kdna-personal-muted">{t("kdnaPersonal.noDraftHint")}</p>
          )}
        </section>
      )}
    </div>
  );
}
