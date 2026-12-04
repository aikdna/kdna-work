import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  libraryPersonalAssets,
  libraryUninstall,
  libraryVisibility,
  type LibraryAssetEntry,
} from "../api";
import { Icon } from "./Icon";
import { LineIllustration } from "./LineIllustration";
import {
  compareVersion,
  displayPersonalTitle,
  evidenceMismatch,
  formatPersonalTime,
  personalErrorKey,
  protectedEntry,
  recoverySlotIndex,
} from "./KdnaPersonalCopy";
import {
  isUnconfirmed,
  readPersonalConfirmations,
  type PersonalConfirmMap,
} from "./KdnaPersonalState";
import { KdnaPersonalRecoveryPanel } from "./KdnaPersonalRecoveryPanel";
import { KdnaPersonalImportPanel } from "./KdnaPersonalImportPanel";
import "./KdnaPersonal.css";

/**
 * The owner-only personal-encryption section. Hidden protected assets remain
 * visible here; the general list only receives protected rows when the owner
 * explicitly makes them visible.
 */
export function KdnaPersonalSection({
  active,
  ownerId,
  refreshKey = 0,
  stateKey = 0,
  onOpen,
  onCreate,
  onChanged,
}: {
  active: boolean;
  ownerId: string;
  refreshKey?: number;
  stateKey?: number;
  onOpen: (entry: LibraryAssetEntry) => void;
  onCreate: () => void;
  onChanged: () => void;
}) {
  const { t, i18n } = useTranslation();
  const [assets, setAssets] = useState<LibraryAssetEntry[]>([]);
  const [confirmations, setConfirmations] = useState<PersonalConfirmMap>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [visibilityTarget, setVisibilityTarget] = useState<LibraryAssetEntry | null>(null);
  const [visibilityError, setVisibilityError] = useState("");
  const [visibilityBusy, setVisibilityBusy] = useState(false);
  const [recoveryTarget, setRecoveryTarget] = useState<LibraryAssetEntry | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<LibraryAssetEntry | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const [importOpen, setImportOpen] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const result = await libraryPersonalAssets();
      if (!result.ok || !Array.isArray(result.assets)) throw new Error("unreadable");
      setAssets(result.assets.filter(protectedEntry));
      setError("");
      setConfirmations(readPersonalConfirmations(ownerId));
    } catch {
      setError(t("kdnaPersonal.unreadable"));
    } finally {
      setLoading(false);
    }
  }, [ownerId, t]);

  useEffect(() => {
    if (active) void load();
  }, [active, load, refreshKey, stateKey]);

  const groups = useMemo(() => {
    const byAsset = new Map<string, LibraryAssetEntry[]>();
    for (const entry of assets) {
      const rows = byAsset.get(entry.asset_id) || [];
      rows.push(entry);
      byAsset.set(entry.asset_id, rows);
    }
    return [...byAsset.entries()]
      .map(([assetId, rows]) => ({
        assetId,
        rows: [...rows].sort((a, b) => compareVersion(b.version, a.version)),
      }))
      .sort((a, b) => {
        const at = a.rows[0]?.added_at || "";
        const bt = b.rows[0]?.added_at || "";
        return bt.localeCompare(at) || a.assetId.localeCompare(b.assetId);
      });
  }, [assets]);

  const pendingWithoutAsset = useMemo(
    () => Object.values(confirmations)
      .filter((record) => isUnconfirmed(record)
        && !assets.some((entry) => entry.asset_id === record.asset_id && entry.version === record.version))
      .sort((a, b) => (b.pending_at || "").localeCompare(a.pending_at || "")),
    [confirmations, assets],
  );

  const setVisibility = async (entry: LibraryAssetEntry, visibility: "visible" | "hidden") => {
    setVisibilityBusy(true);
    setVisibilityError("");
    try {
      const result = await libraryVisibility({ asset_id: entry.asset_id, version: entry.version, visibility });
      if (!result.ok) {
        setVisibilityError(t(personalErrorKey(result.code)));
        return;
      }
      setVisibilityTarget(null);
      await load();
      onChanged();
    } catch {
      setVisibilityError(t("kdnaPersonal.errors.KDNA_PROTECTION_UNKNOWN"));
    } finally {
      setVisibilityBusy(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget || deleteBusy) return;
    setDeleteBusy(true);
    setDeleteError("");
    try {
      const res = await libraryUninstall(deleteTarget.asset_id, deleteTarget.version, {
        confirmProtected: true,
      });
      if (!res.ok) {
        setDeleteError(res.error || t("kdnaLibrary.real.deleteFailed"));
        return;
      }
      setDeleteTarget(null);
      await load();
      onChanged();
    } catch {
      setDeleteError(t("kdnaLibrary.real.deleteFailed"));
    } finally {
      setDeleteBusy(false);
    }
  };

  const rowProps = {
    ownerId,
    confirmations,
    language: i18n.language,
    onOpen,
    onResolve: (entry: LibraryAssetEntry) => setRecoveryTarget(entry),
    onAskVisible: (entry: LibraryAssetEntry) => { setVisibilityError(""); setVisibilityTarget(entry); },
    onAskDelete: (entry: LibraryAssetEntry) => { setDeleteError(""); setDeleteTarget(entry); },
    setVisibility,
    visibilityBusy,
  };

  return (
    <section className="kdna-personal-section" data-testid="kdna-personal-section">
      <div className="kdna-personal-header">
        <div>
          <h2><Icon name="shield" size={17} />{t("kdnaPersonal.sectionTitle")}</h2>
          <p>{t("kdnaPersonal.sectionHint")}</p>
        </div>
        <div className="kdna-personal-header-actions">
          <button type="button" className="kdna-personal-secondary" onClick={() => setImportOpen(true)} data-testid="kdna-personal-import-start">
            <Icon name="download" size={15} />{t("kdnaPersonal.importAction")}
          </button>
          <button type="button" className="kdna-personal-secondary" onClick={onCreate} data-testid="kdna-personal-save-start">
            <Icon name="plus" size={15} />{t("kdnaPersonal.saveAction")}
          </button>
        </div>
      </div>

      {importOpen && (
        <KdnaPersonalImportPanel
          onClose={() => { setImportOpen(false); void load(); }}
          onImported={() => { void load(); onChanged(); }}
          onOpenReader={(entry) => { setImportOpen(false); onOpen(entry); }}
        />
      )}

      {loading && <p className="kdna-personal-muted" role="status">{t("kdnaPersonal.loading")}</p>}
      {error && <p className="kdna-personal-error" role="alert">{error} <button type="button" className="kdna-personal-text" onClick={() => void load()}>{t("kdnaPersonal.retry")}</button></p>}
      {visibilityError && <p className="kdna-personal-error" role="alert" data-testid="kdna-personal-visibility-error">{visibilityError}</p>}
      {deleteError && <p className="kdna-personal-error" role="alert" data-testid="kdna-personal-delete-error">{deleteError}</p>}

      {pendingWithoutAsset.map((record) => (
        <div className="kdna-personal-pending" key={`${record.asset_id}@${record.version}`} data-testid="kdna-personal-pending">
          <strong>{t("kdnaPersonal.recoveryLostTitle")}</strong>
          <p>{record.orphan_key ? t("kdnaPersonal.recoveryOrphanBody") : t("kdnaPersonal.recoveryLostBody")}</p>
          <details className="kdna-personal-technical">
            <summary>{t("kdnaPersonal.technical")}</summary>
            <code>{record.asset_id} · v{record.version}</code>
          </details>
          <button type="button" className="kdna-personal-text" onClick={() => void load()}>{t("kdnaPersonal.refreshing")}</button>
        </div>
      ))}

      {!loading && !error && groups.length === 0 && pendingWithoutAsset.length === 0 && (
        <div className="kdna-personal-empty" data-testid="kdna-personal-empty">
          <LineIllustration name="portable-judgment" className="kdna-personal-empty-illustration" />
          <h3>{t("kdnaPersonal.emptyTitle")}</h3>
          <p>{t("kdnaPersonal.emptyBody")}</p>
          <button type="button" className="kdna-personal-primary" onClick={onCreate} data-testid="kdna-personal-empty-save">
            {t("kdnaPersonal.saveAction")}<Icon name="chevronRight" size={15} />
          </button>
          <p className="kdna-personal-muted">{t("kdnaPersonal.importLater")}</p>
        </div>
      )}

      {groups.length > 0 && (
        <ul className="kdna-personal-groups">
          {groups.map((group) => {
            const [latest, ...older] = group.rows;
            return (
              <li key={group.assetId} className="kdna-personal-group" data-testid="kdna-personal-group" data-asset-id={group.assetId}>
                <PersonalVersionRow entry={latest} latest {...rowProps} />
                {older.length > 0 && (
                  <details className="kdna-personal-versions">
                    <summary>{t("kdnaPersonal.moreVersions")} · {older.length}</summary>
                    <ul>
                      {older.map((entry) => <li key={entry.version}><PersonalVersionRow entry={entry} latest={false} {...rowProps} /></li>)}
                    </ul>
                  </details>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {visibilityTarget && (
        <div className="kdna-personal-dialog-backdrop">
          <div className="kdna-personal-dialog" role="alertdialog" aria-modal="true" aria-labelledby="kdna-personal-visible-title">
            <h2 id="kdna-personal-visible-title">{t("kdnaPersonal.showConfirmTitle")}</h2>
            <p>{t("kdnaPersonal.showConfirmBody")}</p>
            <div className="kdna-personal-footer-actions">
              <button type="button" className="kdna-personal-primary" disabled={visibilityBusy} onClick={() => void setVisibility(visibilityTarget, "visible")} data-testid="kdna-personal-visible-confirm">
                {t("kdnaPersonal.showConfirm")}
              </button>
              <button type="button" className="kdna-personal-text" onClick={() => setVisibilityTarget(null)} disabled={visibilityBusy}>{t("kdnaPersonal.cancel")}</button>
            </div>
          </div>
        </div>
      )}

      {deleteTarget && (
        <div className="kdna-personal-dialog-backdrop">
          <div className="kdna-personal-dialog" role="alertdialog" aria-modal="true" aria-labelledby="kdna-personal-delete-title" data-testid="kdna-personal-delete-dialog">
            <h2 id="kdna-personal-delete-title">{t("kdnaLibrary.real.deleteConfirmTitle")}</h2>
            <p>
              {t("kdnaLibrary.real.deleteProtectedConfirmBody", {
                title: displayPersonalTitle(deleteTarget, t("kdnaPersonal.neutralTitle")),
                version: deleteTarget.version,
              })}
            </p>
            <div className="kdna-personal-footer-actions">
              <button type="button" className="kdna-personal-primary" disabled={deleteBusy} onClick={() => void confirmDelete()} data-testid="kdna-personal-delete-confirm">
                {t("kdnaLibrary.real.deleteProtectedConfirmButton")}
              </button>
              <button type="button" className="kdna-personal-text" onClick={() => setDeleteTarget(null)} disabled={deleteBusy}>{t("kdnaPersonal.cancel")}</button>
            </div>
          </div>
        </div>
      )}

      {recoveryTarget && (
        <KdnaPersonalRecoveryPanel
          entry={recoveryTarget}
          ownerId={ownerId}
          onClose={() => setRecoveryTarget(null)}
          onChanged={() => { void load(); onChanged(); }}
        />
      )}
    </section>
  );
}

function PersonalVersionRow({
  entry,
  latest,
  confirmations,
  language,
  onOpen,
  onResolve,
  onAskVisible,
  onAskDelete,
  setVisibility,
  visibilityBusy,
}: {
  entry: LibraryAssetEntry;
  latest: boolean;
  ownerId: string;
  confirmations: PersonalConfirmMap;
  language: string;
  onOpen: (entry: LibraryAssetEntry) => void;
  onResolve: (entry: LibraryAssetEntry) => void;
  onAskVisible: (entry: LibraryAssetEntry) => void;
  onAskDelete: (entry: LibraryAssetEntry) => void;
  setVisibility: (entry: LibraryAssetEntry, visibility: "visible" | "hidden") => Promise<void>;
  visibilityBusy: boolean;
}) {
  const { t } = useTranslation();
  const record = confirmations[`${entry.asset_id}@${entry.version}`];
  const unconfirmed = isUnconfirmed(record);
  const hidden = entry.visibility !== "visible";
  const stale = evidenceMismatch(entry);
  const lastRead = entry.protection?.last_read;
  const recoveryIndex = recoverySlotIndex(entry.protection?.slots, entry.protection?.recovery_slot_index);
  const slot = entry.protection?.slots?.find((row) => row.index === lastRead?.slot_index);
  const source = slot?.slot === "recovery" || lastRead?.slot_index === recoveryIndex
    ? t("kdnaPersonal.readByRecovery")
    : t("kdnaPersonal.readByDevice");
  return (
    <div className="kdna-personal-row" data-testid="kdna-personal-row" data-version={entry.version} data-hidden={String(hidden)}>
      <button type="button" className="kdna-personal-row-main" onClick={() => onOpen(entry)} data-testid="kdna-personal-open">
        <span className="kdna-personal-lock" aria-hidden="true"><Icon name="shield" size={17} /></span>
        <span className="kdna-personal-row-copy">
          <strong>{displayPersonalTitle(entry, t("kdnaPersonal.neutralTitle"))}</strong>
          <small>v{entry.version}{latest ? ` · ${t("kdnaPersonal.latest")}` : ""} · {hidden ? t("kdnaPersonal.hidden") : t("kdnaPersonal.visible")}</small>
        </span>
        <Icon name="chevronRight" size={16} />
      </button>
      <div className="kdna-personal-row-meta">
        {lastRead?.at ? (
          <span>{t("kdnaPersonal.lastRead")}: {formatPersonalTime(lastRead.at, language)} · {source}</span>
        ) : (
          <span>{t("kdnaPersonal.neverRead")}</span>
        )}
        <span className="kdna-personal-badges">
          {unconfirmed && (
            <button type="button" className="kdna-personal-badge is-warn" onClick={() => onResolve(entry)} title={t("kdnaPersonal.recoveryUnconfirmedHint")} data-testid="kdna-personal-unconfirmed">
              {t("kdnaPersonal.recoveryUnconfirmed")}
            </button>
          )}
          {record?.orphan_key && <span className="kdna-personal-badge is-warn">{t("kdnaPersonal.recoveryOrphanTitle")}</span>}
          {stale && <span className="kdna-personal-badge is-warn" title={t("kdnaPersonal.evidenceMismatchHint")} data-testid="kdna-personal-stale">{t("kdnaPersonal.evidenceMismatch")}</span>}
        </span>
      </div>
      <div className="kdna-personal-row-actions">
        {hidden ? (
          <button type="button" className="kdna-personal-text" disabled={visibilityBusy} onClick={() => onAskVisible(entry)} data-testid="kdna-personal-show">
            {t("kdnaPersonal.showAction")}
          </button>
        ) : (
          <button type="button" className="kdna-personal-text" disabled={visibilityBusy} onClick={() => void setVisibility(entry, "hidden")} data-testid="kdna-personal-hide">
            {t("kdnaPersonal.hideAction")}
          </button>
        )}
        <button type="button" className="kdna-personal-text" disabled={visibilityBusy} onClick={() => onAskDelete(entry)} data-testid="kdna-personal-delete">
          {t("kdnaLibrary.real.deleteAction")}
        </button>
        <small>{hidden ? t("kdnaPersonal.hiddenHint") : t("kdnaPersonal.visibleHint")}</small>
      </div>
    </div>
  );
}
