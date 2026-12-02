import { useCallback, useRef } from "react";
import { useTranslation } from "react-i18next";
import { claimKdnaDialog, isTauri, releaseKdnaSelection } from "../../tauri";
import { isKdnaFileName, readDroppedKdnaFiles } from "../../openFile";
import { Icon } from "../Icon";
import { KdnaReaderHost } from "./KdnaReaderHost";
import {
  sanitizeReaderFileName,
  type ExternalReaderOpenInput,
  type ReaderTabItem,
  type RecentShelfItem,
  type WorkReaderActionHandlers,
} from "./kdnaReaderTypes";
import "./kdnaReaderSurface.css";

/**
 * Sanitized recent reading shelf. Never stores or displays host filesystem
 * paths—only sanitized basenames, asset IDs, versions, and digests.
 */
export function KdnaRecentShelf({
  items,
  onOpenShelfItem,
  onRemoveShelfItem,
}: {
  items: RecentShelfItem[];
  onOpenShelfItem?: (item: RecentShelfItem) => void;
  onRemoveShelfItem?: (key: string) => void;
}) {
  const { t } = useTranslation();
  return (
    <section className="kdna-reader-shelf" data-testid="kdna-reader-recent-shelf">
      <div className="kdna-reader-workbar-row">
        <strong>{t("kdnaReader.recentShelfTitle")}</strong>
      </div>
      {items.length === 0 ? (
        <p className="reading-note" data-testid="kdna-reader-recent-empty">
          {t("kdnaReader.recentShelfEmpty")}
        </p>
      ) : (
        <ul className="kdna-reader-shelf-list">
          {items.map((item) => (
            <li key={item.key} className="kdna-reader-shelf-card" data-testid="kdna-reader-shelf-item">
              <button
                type="button"
                className="kdna-reader-shelf-open"
                disabled={!onOpenShelfItem}
                title={t("kdnaReader.recentShelfOpen")}
                onClick={() => onOpenShelfItem?.(item)}
              >
                <strong>{item.title}</strong>
                <small>
                  {sanitizeReaderFileName(item.fileName)}
                  {item.version ? ` · v${item.version}` : ""}
                </small>
              </button>
              {onRemoveShelfItem && (
                <button
                  type="button"
                  className="kdna-reader-tab-close"
                  aria-label={t("kdnaReader.recentShelfRemove")}
                  title={t("kdnaReader.recentShelfRemove")}
                  onClick={() => onRemoveShelfItem(item.key)}
                >
                  ×
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/**
 * Browser-style multi-tab KDNA Reader workspace. Keeps every open tab mounted
 * while inactive so each tab preserves its independent `ReadSession`, unlocked
 * memory state, active entry/page, search query, and scroll position.
 */
export function KdnaReaderTabs({
  tabs,
  activeTabId,
  recentShelf,
  onSelectTab,
  onCloseTab,
  onUpdateTab,
  onOpenExternalFiles,
  onOpenShelfItem,
  onRemoveShelfItem,
  onBackToLibrary,
  onStartTaskWithJudgment,
  onReviseAsset,
  onSavePublicToVault,
  onImportedToVault,
  onRerunTask,
}: {
  tabs: ReaderTabItem[];
  activeTabId: string | null;
  recentShelf: RecentShelfItem[];
  onSelectTab: (tabId: string) => void;
  onCloseTab: (tabId: string) => void;
  onUpdateTab: (tabId: string, patch: Partial<ReaderTabItem>) => void;
  onOpenExternalFiles: (files: ExternalReaderOpenInput[]) => void;
  onOpenShelfItem?: (item: RecentShelfItem) => void;
  onRemoveShelfItem?: (key: string) => void;
  onBackToLibrary?: () => void;
} & WorkReaderActionHandlers) {
  const { t } = useTranslation();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const handleOpenLocal = useCallback(async () => {
    if (isTauri()) {
      const claimed = await claimKdnaDialog();
      if (claimed.length > 0) {
        onOpenExternalFiles(
          claimed.map((file) => ({
            kind: "selection" as const,
            selectionId: file.selectionId,
            fileName: sanitizeReaderFileName(file.fileName),
            sizeBytes: file.sizeBytes,
            sha256: file.sha256,
          })),
        );
      }
      return;
    }
    fileInputRef.current?.click();
  }, [onOpenExternalFiles]);

  const handleFileInputChange = useCallback(
    async (event: React.ChangeEvent<HTMLInputElement>) => {
      const files = event.target.files;
      if (!files?.length) return;
      const loaded = await readDroppedKdnaFiles(files);
      event.target.value = "";
      if (loaded.length > 0) {
        onOpenExternalFiles(
          loaded.map((item) => ({
            kind: "bytes" as const,
            fileName: sanitizeReaderFileName(item.name),
            bytes: item.bytes,
          })),
        );
      }
    },
    [onOpenExternalFiles],
  );

  const handleDrop = useCallback(
    (event: React.DragEvent<HTMLDivElement>) => {
      const dt = event.dataTransfer;
      if (!dt?.files?.length) return;
      const files = Array.from(dt.files);
      if (!files.every((file) => isKdnaFileName(file.name))) return;
      event.preventDefault();
      event.stopPropagation();
      void readDroppedKdnaFiles(files).then((loaded) => {
        if (!loaded.length) return;
        onOpenExternalFiles(
          loaded.map((item) => ({
            kind: "bytes" as const,
            fileName: sanitizeReaderFileName(item.name),
            bytes: item.bytes,
          })),
        );
      });
    },
    [onOpenExternalFiles],
  );

  const handleClose = useCallback(
    (tab: ReaderTabItem) => {
      if (tab.descriptor.kind === "selection") {
        void Promise.resolve(releaseKdnaSelection(tab.descriptor.selectionId)).catch(() => {});
      }
      onCloseTab(tab.tabId);
    },
    [onCloseTab],
  );

  const sourceBadge = (tab: ReaderTabItem): string => {
    if (tab.descriptor.kind === "library-protected") return t("kdnaReader.sourceVault");
    if (tab.descriptor.kind === "library-public") return t("kdnaReader.sourceLibrary");
    return t("kdnaReader.sourceLocal");
  };

  const effectiveActiveTabId = tabs.some((tab) => tab.tabId === activeTabId)
    ? activeTabId
    : (tabs[tabs.length - 1]?.tabId ?? null);

  return (
    <div
      className="kdna-reader-surface"
      data-testid="kdna-embedded-reader"
      onDragOver={(event) => event.preventDefault()}
      onDrop={handleDrop}
    >
      <input
        ref={fileInputRef}
        type="file"
        accept=".kdna"
        multiple
        hidden
        data-testid="kdna-reader-file-input"
        onChange={(event) => void handleFileInputChange(event)}
      />

      <div className="kdna-reader-tabbar" data-testid="kdna-reader-tabbar">
        {onBackToLibrary && (
          <button
            type="button"
            className="kdna-reader-btn"
            data-testid="kdna-real-back"
            onClick={onBackToLibrary}
          >
            <Icon name="arrowLeft" size={14} />
            {t("kdnaReader.backToLibrary")}
          </button>
        )}

        <div
          className="kdna-reader-tablist"
          role="tablist"
          aria-label={t("kdnaReader.tabsAria")}
          data-testid="kdna-reader-tablist"
        >
          {tabs.map((tab) => {
            const isActive = tab.tabId === effectiveActiveTabId;
            return (
              <div
                key={tab.tabId}
                className={`kdna-reader-tab${isActive ? " is-active" : ""}`}
                data-testid="kdna-reader-tab"
                data-tab-id={tab.tabId}
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  className="kdna-reader-tab-select"
                  data-testid="kdna-reader-tab-select"
                  onClick={() => onSelectTab(tab.tabId)}
                >
                  {tab.protected && <Icon name="shield" size={12} />}
                  <span className="kdna-reader-tab-title">{tab.title}</span>
                  {tab.version && <span className="kdna-reader-tab-badge">v{tab.version}</span>}
                  <span className="kdna-reader-tab-badge">{sourceBadge(tab)}</span>
                </button>
                <button
                  type="button"
                  className="kdna-reader-tab-close"
                  aria-label={t("kdnaReader.closeTab")}
                  title={t("kdnaReader.closeTab")}
                  data-testid="kdna-reader-tab-close"
                  onClick={() => handleClose(tab)}
                >
                  ×
                </button>
              </div>
            );
          })}
        </div>

        <div className="kdna-reader-tabbar-actions">
          <button
            type="button"
            className="kdna-reader-btn"
            data-testid="kdna-reader-open-file"
            onClick={() => void handleOpenLocal()}
          >
            <Icon name="folder" size={13} />
            {t("kdnaReader.openLocal")}
          </button>
        </div>
      </div>

      {tabs.length === 0 ? (
        <>
          <div className="kdna-reader-empty" data-testid="kdna-reader-empty">
            <Icon name="book" size={24} />
            <h3>{t("kdnaReader.emptyTitle")}</h3>
            <p>{t("kdnaReader.emptyHint")}</p>
            <p className="reading-note">{t("kdnaReader.dropHint")}</p>
            <button
              type="button"
              className="kdna-reader-btn is-primary"
              onClick={() => void handleOpenLocal()}
            >
              {t("kdnaReader.openLocal")}
            </button>
          </div>
          <KdnaRecentShelf
            items={recentShelf}
            onOpenShelfItem={onOpenShelfItem}
            onRemoveShelfItem={onRemoveShelfItem}
          />
        </>
      ) : (
        tabs.map((tab) => {
          const isActive = tab.tabId === effectiveActiveTabId;
          return (
            <div
              key={tab.tabId}
              className="kdna-reader-tab-panel"
              hidden={!isActive}
              data-testid="kdna-reader-tab-panel"
            >
              <KdnaReaderHost
                tabId={tab.tabId}
                active={isActive}
                descriptor={tab.descriptor}
                initialEntry={tab.activeEntry}
                initialPage={tab.activePage}
                initialJudgmentId={tab.activeJudgmentId}
                initialScrollY={tab.scrollY}
                initialIssueQuery={tab.issueQuery}
                onBack={onBackToLibrary}
                onTabMetaChange={(meta) => onUpdateTab(tab.tabId, meta)}
                onReadingStateChange={(state) => onUpdateTab(tab.tabId, state)}
                onStartTaskWithJudgment={onStartTaskWithJudgment}
                onReviseAsset={onReviseAsset}
                onSavePublicToVault={onSavePublicToVault}
                onImportedToVault={onImportedToVault}
                onRerunTask={onRerunTask}
              />
            </div>
          );
        })
      )}
    </div>
  );
}
