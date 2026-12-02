import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { displaySessionTitle } from "../humanize";
import type { SessionInfo } from "../types";
import {
  createUnifiedMemory,
  deleteUnifiedMemory,
  distillConversationToNote,
  listUnifiedMemories,
  updateMemorySettings,
  updateUnifiedMemory,
  type MemoryCategory,
  type UnifiedMemoryItem,
} from "../api/soulMemoryNotes";
import "./ChatHistoryMemoryDrawer.css";

export type ChatDrawerTab = "history" | "memory";

export interface ChatHistoryMemoryDrawerProps {
  open: boolean;
  initialTab?: ChatDrawerTab;
  onClose: () => void;
  sessions: SessionInfo[];
  activeSessionId?: string;
  onSelectSession: (id: string, workspace: string, agent: string) => void;
  onRenameSession: (id: string, title: string) => Promise<void> | void;
  onDeleteSession: (id: string) => Promise<void> | void;
  onOpenNotes?: () => void;
  onOpenSoul?: () => void;
}

const MEMORY_CATEGORIES: MemoryCategory[] = ["identity", "preference", "project", "fact"];

/**
 * Chat-Adjacent [ History | Memory ] Drawer.
 *
 * History Tab:
 * - Searchable conversation list with per-row overflow menu:
 *   Rename, Distill Judgment to Notes (with toast link), and confirmation-gated Delete
 *   explicitly noting cascade memory cleanup.
 * - Deliberately NO global "Clear All History" button.
 *
 * Memory Tab:
 * - Auto-learning switch, search bar, 4 category filters (identity/preference/project/fact),
 *   manual Add Memory, per-item Pin/Edit/Delete, and collapsible Superseded version viewer.
 */
export function ChatHistoryMemoryDrawer({
  open,
  initialTab = "history",
  onClose,
  sessions,
  activeSessionId,
  onSelectSession,
  onRenameSession,
  onDeleteSession,
  onOpenNotes,
  onOpenSoul,
}: ChatHistoryMemoryDrawerProps) {
  const { t, i18n } = useTranslation();

  const [tab, setTab] = useState<ChatDrawerTab>(initialTab);
  const [historyQuery, setHistoryQuery] = useState("");
  const [openMenuSessionId, setOpenMenuSessionId] = useState<string | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<SessionInfo | null>(null);
  const [deletingSession, setDeletingSession] = useState(false);
  const [distillingId, setDistillingId] = useState<string | null>(null);
  const [distillToast, setDistillToast] = useState<{
    kind: "success" | "error";
    text: string;
    soulCandidatesAdded?: number;
  } | null>(null);

  // Memory Tab state
  const [memoryItems, setMemoryItems] = useState<UnifiedMemoryItem[]>([]);
  const [autoLearning, setAutoLearning] = useState(true);
  const [memoryLoading, setMemoryLoading] = useState(false);
  const [memoryError, setMemoryError] = useState<string | null>(null);
  const [memoryQuery, setMemoryQuery] = useState("");
  const [memoryCategory, setMemoryCategory] = useState<MemoryCategory | "">("");
  const [showSuperseded, setShowSuperseded] = useState(false);
  const [supersededCount, setSupersededCount] = useState(0);
  const [addingMemory, setAddingMemory] = useState(false);
  const [newMemCategory, setNewMemCategory] = useState<MemoryCategory>("preference");
  const [newMemContent, setNewMemContent] = useState("");
  const [editingMemId, setEditingMemId] = useState<string | null>(null);
  const [editMemCategory, setEditMemCategory] = useState<MemoryCategory>("preference");
  const [editMemContent, setEditMemContent] = useState("");
  const [memoryBusyId, setMemoryBusyId] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setTab(initialTab);
      setOpenMenuSessionId(null);
      setRenamingId(null);
      setDeleteTarget(null);
      setDistillToast(null);
    }
  }, [open, initialTab]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (deleteTarget) {
          if (!deletingSession) setDeleteTarget(null);
        } else if (openMenuSessionId) {
          setOpenMenuSessionId(null);
        } else {
          onClose();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, deleteTarget, deletingSession, openMenuSessionId, onClose]);

  const loadMemories = useCallback(async () => {
    setMemoryLoading(true);
    setMemoryError(null);
    try {
      const res = await listUnifiedMemories({
        category: memoryCategory,
        q: memoryQuery,
        include_superseded: showSuperseded,
      });
      if (!res.ok) {
        setMemoryError(res.error || t("chatDrawer.memoryLoadFailed"));
        return;
      }
      setMemoryItems(res.items);
      setAutoLearning(res.auto_learning);
      setSupersededCount(res.superseded_count);
    } catch (err) {
      setMemoryError(err instanceof Error ? err.message : t("chatDrawer.memoryLoadFailed"));
    } finally {
      setMemoryLoading(false);
    }
  }, [memoryCategory, memoryQuery, showSuperseded, t]);

  useEffect(() => {
    if (open && tab === "memory") {
      void loadMemories();
    }
  }, [open, tab, loadMemories]);

  useEffect(() => {
    if (!open) return;
    const onMemUpdated = () => {
      if (tab === "memory") void loadMemories();
    };
    window.addEventListener("coworker:memory-updated", onMemUpdated);
    return () => window.removeEventListener("coworker:memory-updated", onMemUpdated);
  }, [open, tab, loadMemories]);

  const filteredSessions = useMemo(() => {
    const q = historyQuery.trim().toLowerCase();
    return sessions.filter((session) => {
      if (!q) return true;
      const localizedTitle = displaySessionTitle(session.title, t);
      return [localizedTitle, session.title, session.session_id, session.workspace, session.agent]
        .filter(Boolean)
        .some((val) => String(val).toLowerCase().includes(q));
    });
  }, [sessions, historyQuery, t]);

  const activeMemories = useMemo(
    () => memoryItems.filter((item) => !item.invalid_at && !item.superseded_by),
    [memoryItems],
  );
  const supersededMemories = useMemo(
    () => memoryItems.filter((item) => Boolean(item.invalid_at || item.superseded_by)),
    [memoryItems],
  );

  if (!open) return null;

  const handleRenameSubmit = async (id: string) => {
    const trimmed = renameDraft.trim();
    if (!trimmed) {
      setRenamingId(null);
      return;
    }
    await onRenameSession(id, trimmed);
    setRenamingId(null);
  };

  const handleDistillSession = async (session: SessionInfo) => {
    if (distillingId) return;
    setOpenMenuSessionId(null);
    setDistillingId(session.session_id);
    setDistillToast(null);
    try {
      const res = await distillConversationToNote(session.session_id);
      if (!res.ok) {
        setDistillToast({
          kind: "error",
          text: res.error || t("chatDrawer.distillFailed"),
        });
        return;
      }
      setDistillToast({
        kind: "success",
        text: t("chatDrawer.distillSuccess", {
          title: displaySessionTitle(session.title, t),
        }),
        soulCandidatesAdded: res.soul_candidates_added || 0,
      });
      window.dispatchEvent(new CustomEvent("coworker:notes-updated"));
      if ((res.soul_candidates_added || 0) > 0) {
        window.dispatchEvent(new CustomEvent("coworker:soul-candidates-updated"));
      }
    } catch (err) {
      setDistillToast({
        kind: "error",
        text: err instanceof Error ? err.message : t("chatDrawer.distillFailed"),
      });
    } finally {
      setDistillingId(null);
    }
  };

  const handleConfirmDeleteSession = async () => {
    if (!deleteTarget || deletingSession) return;
    setDeletingSession(true);
    try {
      await onDeleteSession(deleteTarget.session_id);
      setDeleteTarget(null);
    } finally {
      setDeletingSession(false);
    }
  };

  const handleToggleAutoLearning = async () => {
    const next = !autoLearning;
    setMemoryBusyId("settings");
    try {
      const res = await updateMemorySettings({ auto_learning: next });
      if (res.ok) setAutoLearning(next);
      else setMemoryError(res.error || t("chatDrawer.memorySaveFailed"));
    } catch (err) {
      setMemoryError(err instanceof Error ? err.message : t("chatDrawer.memorySaveFailed"));
    } finally {
      setMemoryBusyId(null);
    }
  };

  const handleCreateMemory = async () => {
    const content = newMemContent.trim();
    if (!content || memoryBusyId) return;
    setMemoryBusyId("create");
    setMemoryError(null);
    try {
      const res = await createUnifiedMemory({
        category: newMemCategory,
        content,
      });
      if (!res.ok) {
        setMemoryError(res.error || t("chatDrawer.memorySaveFailed"));
        return;
      }
      setNewMemContent("");
      setAddingMemory(false);
      await loadMemories();
    } catch (err) {
      setMemoryError(err instanceof Error ? err.message : t("chatDrawer.memorySaveFailed"));
    } finally {
      setMemoryBusyId(null);
    }
  };

  const handleTogglePin = async (item: UnifiedMemoryItem) => {
    if (memoryBusyId) return;
    setMemoryBusyId(item.id);
    setMemoryError(null);
    try {
      const res = await updateUnifiedMemory(item.id, { pinned: !item.pinned });
      if (!res.ok) {
        setMemoryError(res.error || t("chatDrawer.memorySaveFailed"));
        return;
      }
      await loadMemories();
    } catch (err) {
      setMemoryError(err instanceof Error ? err.message : t("chatDrawer.memorySaveFailed"));
    } finally {
      setMemoryBusyId(null);
    }
  };

  const handleSaveEditMemory = async (id: string) => {
    const content = editMemContent.trim();
    if (!content || memoryBusyId) return;
    setMemoryBusyId(id);
    setMemoryError(null);
    try {
      const res = await updateUnifiedMemory(id, {
        content,
        category: editMemCategory,
      });
      if (!res.ok) {
        setMemoryError(res.error || t("chatDrawer.memorySaveFailed"));
        return;
      }
      setEditingMemId(null);
      await loadMemories();
    } catch (err) {
      setMemoryError(err instanceof Error ? err.message : t("chatDrawer.memorySaveFailed"));
    } finally {
      setMemoryBusyId(null);
    }
  };

  const handleDeleteMemory = async (id: string) => {
    if (memoryBusyId) return;
    setMemoryBusyId(id);
    setMemoryError(null);
    try {
      const res = await deleteUnifiedMemory(id);
      if (!res.ok) {
        setMemoryError(res.error || t("chatDrawer.memoryDeleteFailed"));
        return;
      }
      await loadMemories();
    } catch (err) {
      setMemoryError(err instanceof Error ? err.message : t("chatDrawer.memoryDeleteFailed"));
    } finally {
      setMemoryBusyId(null);
    }
  };

  const categoryLabel = (cat: MemoryCategory): string =>
    t(`chatDrawer.category.${cat}`);

  return (
    <div className="chm-root" data-testid="chat-history-memory-drawer">
      <div className="chm-scrim" data-testid="chat-drawer-scrim" onClick={onClose} />
      <aside
        className="chm-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={t("chatDrawer.ariaLabel")}
      >
        <header className="chm-header">
          <div className="chm-seg" role="tablist" aria-label={t("chatDrawer.tabsAria")}>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "history"}
              className={`chm-seg-btn${tab === "history" ? " is-active" : ""}`}
              data-testid="chat-drawer-tab-history"
              onClick={() => setTab("history")}
            >
              <Icon name="clock" size={14} />
              <span>{t("chatDrawer.tabHistory")}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "memory"}
              className={`chm-seg-btn${tab === "memory" ? " is-active" : ""}`}
              data-testid="chat-drawer-tab-memory"
              onClick={() => setTab("memory")}
            >
              <Icon name="sparkle" size={14} />
              <span>{t("chatDrawer.tabMemory")}</span>
            </button>
          </div>
          <button
            type="button"
            className="chm-close"
            data-testid="chat-drawer-close"
            aria-label={t("common.close")}
            onClick={onClose}
          >
            <Icon name="x" size={16} />
          </button>
        </header>

        <div className="chm-body">
          {tab === "history" && (
            <div data-testid="chat-drawer-history-panel" className="flex flex-col gap-3">
              <div className="chm-search-box">
                <Icon name="search" size={14} className="text-muted shrink-0" />
                <input
                  type="search"
                  className="chm-search-input"
                  data-testid="chat-drawer-history-search"
                  placeholder={t("chatDrawer.historySearchPlaceholder")}
                  aria-label={t("chatDrawer.historySearchPlaceholder")}
                  value={historyQuery}
                  onChange={(event) => setHistoryQuery(event.target.value)}
                />
              </div>

              {distillToast && (
                <div
                  className={`chm-toast${distillToast.kind === "error" ? " is-error" : ""}`}
                  role={distillToast.kind === "error" ? "alert" : "status"}
                  data-testid="chat-drawer-distill-toast"
                >
                  <span>{distillToast.text}</span>
                  {distillToast.kind === "success" && (
                    <div className="chm-toast-actions">
                      {onOpenNotes && (
                        <button
                          type="button"
                          className="chm-btn is-primary"
                          data-testid="chat-drawer-toast-open-notes"
                          onClick={() => {
                            onClose();
                            onOpenNotes();
                          }}
                        >
                          {t("chatDrawer.openNotesAction")}
                        </button>
                      )}
                      {onOpenSoul && (distillToast.soulCandidatesAdded ?? 0) > 0 && (
                        <button
                          type="button"
                          className="chm-btn"
                          data-testid="chat-drawer-toast-open-soul"
                          onClick={() => {
                            onClose();
                            onOpenSoul();
                          }}
                        >
                          {t("chatDrawer.reviewSoulCandidates", {
                            count: distillToast.soulCandidatesAdded,
                          })}
                        </button>
                      )}
                    </div>
                  )}
                </div>
              )}

              {filteredSessions.length === 0 ? (
                <p className="chm-empty" data-testid="chat-drawer-history-empty">
                  {historyQuery.trim()
                    ? t("chatDrawer.historyNoMatches")
                    : t("chatDrawer.historyEmpty")}
                </p>
              ) : (
                <ul className="chm-session-list" data-testid="chat-drawer-session-list">
                  {filteredSessions.map((session) => {
                    const isCurrent = session.session_id === activeSessionId;
                    const isRenaming = renamingId === session.session_id;
                    const menuIsOpen = openMenuSessionId === session.session_id;
                    const isDistilling = distillingId === session.session_id;
                    const title = displaySessionTitle(session.title, t);
                    return (
                      <li
                        key={session.session_id}
                        className={`chm-session-row${isCurrent ? " is-active" : ""}`}
                        data-testid="chat-drawer-session-row"
                        data-session-id={session.session_id}
                      >
                        {isRenaming ? (
                          <div className="chm-inline-edit">
                            <input
                              type="text"
                              className="chm-input"
                              data-testid="chat-drawer-rename-input"
                              value={renameDraft}
                              autoFocus
                              onChange={(event) => setRenameDraft(event.target.value)}
                              onKeyDown={(event) => {
                                if (event.key === "Enter") void handleRenameSubmit(session.session_id);
                                if (event.key === "Escape") setRenamingId(null);
                              }}
                            />
                            <div className="chm-toast-actions">
                              <button
                                type="button"
                                className="chm-btn is-primary"
                                data-testid="chat-drawer-rename-save"
                                onClick={() => void handleRenameSubmit(session.session_id)}
                              >
                                {t("common.save")}
                              </button>
                              <button
                                type="button"
                                className="chm-btn"
                                onClick={() => setRenamingId(null)}
                              >
                                {t("common.cancel")}
                              </button>
                            </div>
                          </div>
                        ) : (
                          <>
                            <button
                              type="button"
                              className="chm-session-select"
                              data-testid="chat-drawer-session-open"
                              onClick={() => {
                                onSelectSession(
                                  session.session_id,
                                  session.workspace || "",
                                  session.agent || "cowork",
                                );
                                onClose();
                              }}
                            >
                              <span className="chm-session-title">{title}</span>
                              <span className="chm-session-meta">
                                {isDistilling
                                  ? t("chatDrawer.distilling")
                                  : session.updated_at
                                    ? new Date(session.updated_at).toLocaleString(i18n.language)
                                    : session.session_id}
                              </span>
                            </button>

                            <div className="chm-row-menu-wrap">
                              <button
                                type="button"
                                className="chm-row-more-btn"
                                aria-label={t("chatDrawer.sessionMoreAria")}
                                aria-expanded={menuIsOpen}
                                data-testid="chat-drawer-session-menu-btn"
                                onClick={() =>
                                  setOpenMenuSessionId((curr) =>
                                    curr === session.session_id ? null : session.session_id,
                                  )
                                }
                              >
                                <Icon name="moreHorizontal" size={16} />
                              </button>

                              {menuIsOpen && (
                                <div
                                  className="chm-row-menu"
                                  role="menu"
                                  data-testid="chat-drawer-session-menu"
                                >
                                  <button
                                    type="button"
                                    role="menuitem"
                                    className="chm-row-menu-item"
                                    data-testid="chat-drawer-rename-btn"
                                    onClick={() => {
                                      setOpenMenuSessionId(null);
                                      setRenameDraft(title);
                                      setRenamingId(session.session_id);
                                    }}
                                  >
                                    <Icon name="pencil" size={14} />
                                    <span>{t("chatDrawer.renameAction")}</span>
                                  </button>
                                  <button
                                    type="button"
                                    role="menuitem"
                                    className="chm-row-menu-item"
                                    data-testid="chat-drawer-distill-btn"
                                    disabled={Boolean(distillingId)}
                                    onClick={() => void handleDistillSession(session)}
                                  >
                                    <Icon name="sparkle" size={14} />
                                    <span>{t("chatDrawer.distillToNoteAction")}</span>
                                  </button>
                                  <button
                                    type="button"
                                    role="menuitem"
                                    className="chm-row-menu-item is-danger"
                                    data-testid="chat-drawer-delete-btn"
                                    onClick={() => {
                                      setOpenMenuSessionId(null);
                                      setDeleteTarget(session);
                                    }}
                                  >
                                    <Icon name="trash" size={14} />
                                    <span>{t("chatDrawer.deleteAction")}</span>
                                  </button>
                                </div>
                              )}
                            </div>
                          </>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          )}

          {tab === "memory" && (
            <div data-testid="chat-drawer-memory-panel" className="flex flex-col gap-3">
              <div className="chm-toggle-card">
                <div className="chm-toggle-copy">
                  <span className="chm-toggle-title">{t("chatDrawer.autoLearningTitle")}</span>
                  <span className="chm-toggle-desc">{t("chatDrawer.autoLearningDesc")}</span>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={autoLearning}
                  className={`chm-switch${autoLearning ? " is-on" : ""}`}
                  data-testid="chat-drawer-auto-learning-toggle"
                  disabled={memoryBusyId === "settings"}
                  onClick={() => void handleToggleAutoLearning()}
                >
                  {autoLearning ? t("chatDrawer.switchOn") : t("chatDrawer.switchOff")}
                </button>
              </div>

              <div className="chm-search-box">
                <Icon name="search" size={14} className="text-muted shrink-0" />
                <input
                  type="search"
                  className="chm-search-input"
                  data-testid="chat-drawer-memory-search"
                  placeholder={t("chatDrawer.memorySearchPlaceholder")}
                  aria-label={t("chatDrawer.memorySearchPlaceholder")}
                  value={memoryQuery}
                  onChange={(event) => setMemoryQuery(event.target.value)}
                />
              </div>

              <div
                className="chm-filter-row"
                role="group"
                aria-label={t("chatDrawer.categoryFilterAria")}
              >
                <button
                  type="button"
                  className={`chm-pill${memoryCategory === "" ? " is-active" : ""}`}
                  data-testid="chat-drawer-mem-filter-all"
                  aria-pressed={memoryCategory === ""}
                  onClick={() => setMemoryCategory("")}
                >
                  {t("chatDrawer.category.all")}
                </button>
                {MEMORY_CATEGORIES.map((cat) => (
                  <button
                    key={cat}
                    type="button"
                    className={`chm-pill${memoryCategory === cat ? " is-active" : ""}`}
                    data-testid={`chat-drawer-mem-filter-${cat}`}
                    aria-pressed={memoryCategory === cat}
                    onClick={() => setMemoryCategory(cat)}
                  >
                    {categoryLabel(cat)}
                  </button>
                ))}
                <button
                  type="button"
                  className="chm-btn is-primary ml-auto"
                  data-testid="chat-drawer-add-memory-toggle"
                  onClick={() => setAddingMemory((prev) => !prev)}
                >
                  <Icon name="plus" size={13} />
                  <span>{t("chatDrawer.addMemoryBtn")}</span>
                </button>
              </div>

              {addingMemory && (
                <div className="chm-add-card" data-testid="chat-drawer-add-memory-form">
                  <select
                    className="chm-select"
                    aria-label={t("chatDrawer.memoryCategoryLabel")}
                    data-testid="chat-drawer-add-memory-category"
                    value={newMemCategory}
                    onChange={(event) => setNewMemCategory(event.target.value as MemoryCategory)}
                  >
                    {MEMORY_CATEGORIES.map((cat) => (
                      <option key={cat} value={cat}>
                        {categoryLabel(cat)}
                      </option>
                    ))}
                  </select>
                  <textarea
                    className="chm-textarea"
                    data-testid="chat-drawer-add-memory-input"
                    placeholder={t("chatDrawer.addMemoryPlaceholder")}
                    value={newMemContent}
                    onChange={(event) => setNewMemContent(event.target.value)}
                  />
                  <div className="chm-toast-actions">
                    <button
                      type="button"
                      className="chm-btn is-primary"
                      data-testid="chat-drawer-add-memory-submit"
                      disabled={!newMemContent.trim() || memoryBusyId === "create"}
                      onClick={() => void handleCreateMemory()}
                    >
                      {t("common.save")}
                    </button>
                    <button
                      type="button"
                      className="chm-btn"
                      onClick={() => {
                        setAddingMemory(false);
                        setNewMemContent("");
                      }}
                    >
                      {t("common.cancel")}
                    </button>
                  </div>
                </div>
              )}

              {memoryError && (
                <div className="chm-toast is-error" role="alert" data-testid="chat-drawer-memory-error">
                  <span>{memoryError}</span>
                </div>
              )}

              {memoryLoading && activeMemories.length === 0 ? (
                <p className="chm-empty">{t("common.loading")}</p>
              ) : activeMemories.length === 0 ? (
                <p className="chm-empty" data-testid="chat-drawer-memory-empty">
                  {t("chatDrawer.memoryEmpty")}
                </p>
              ) : (
                <ul className="chm-memory-list" data-testid="chat-drawer-memory-list">
                  {activeMemories.map((item) => {
                    const isEditing = editingMemId === item.id;
                    const isBusy = memoryBusyId === item.id;
                    return (
                      <li
                        key={item.id}
                        className={`chm-memory-card${item.pinned ? " is-pinned" : ""}`}
                        data-testid="chat-drawer-memory-card"
                        data-memory-id={item.id}
                      >
                        <div className="chm-memory-top">
                          <div className="chm-memory-badges">
                            <span className="chm-cat-tag">{categoryLabel(item.category)}</span>
                            {item.pinned && (
                              <span className="chm-cat-tag is-pin">{t("chatDrawer.pinnedBadge")}</span>
                            )}
                          </div>
                          <div className="chm-memory-actions">
                            <button
                              type="button"
                              className="chm-btn is-ghost"
                              aria-label={item.pinned ? t("chatDrawer.unpinAction") : t("chatDrawer.pinAction")}
                              title={item.pinned ? t("chatDrawer.unpinAction") : t("chatDrawer.pinAction")}
                              data-testid="chat-drawer-mem-pin"
                              disabled={isBusy}
                              onClick={() => void handleTogglePin(item)}
                            >
                              <Icon name="pin" size={13} />
                            </button>
                            <button
                              type="button"
                              className="chm-btn is-ghost"
                              aria-label={t("chatDrawer.editAction")}
                              title={t("chatDrawer.editAction")}
                              data-testid="chat-drawer-mem-edit"
                              disabled={isBusy}
                              onClick={() => {
                                setEditingMemId(item.id);
                                setEditMemCategory(item.category);
                                setEditMemContent(item.content);
                              }}
                            >
                              <Icon name="pencil" size={13} />
                            </button>
                            <button
                              type="button"
                              className="chm-btn is-ghost"
                              aria-label={t("chatDrawer.deleteAction")}
                              title={t("chatDrawer.deleteAction")}
                              data-testid="chat-drawer-mem-delete"
                              disabled={isBusy}
                              onClick={() => void handleDeleteMemory(item.id)}
                            >
                              <Icon name="trash" size={13} />
                            </button>
                          </div>
                        </div>

                        {isEditing ? (
                          <div className="chm-inline-edit">
                            <select
                              className="chm-select"
                              aria-label={t("chatDrawer.memoryCategoryLabel")}
                              value={editMemCategory}
                              onChange={(event) =>
                                setEditMemCategory(event.target.value as MemoryCategory)
                              }
                            >
                              {MEMORY_CATEGORIES.map((cat) => (
                                <option key={cat} value={cat}>
                                  {categoryLabel(cat)}
                                </option>
                              ))}
                            </select>
                            <textarea
                              className="chm-textarea"
                              data-testid="chat-drawer-mem-edit-input"
                              value={editMemContent}
                              onChange={(event) => setEditMemContent(event.target.value)}
                            />
                            <div className="chm-toast-actions">
                              <button
                                type="button"
                                className="chm-btn is-primary"
                                data-testid="chat-drawer-mem-edit-save"
                                disabled={!editMemContent.trim() || isBusy}
                                onClick={() => void handleSaveEditMemory(item.id)}
                              >
                                {t("common.save")}
                              </button>
                              <button
                                type="button"
                                className="chm-btn"
                                onClick={() => setEditingMemId(null)}
                              >
                                {t("common.cancel")}
                              </button>
                            </div>
                          </div>
                        ) : (
                          <p className="chm-memory-content">{item.content}</p>
                        )}

                        <div className="chm-memory-foot">
                          <span>
                            {item.valid_at || item.created_at
                              ? new Date(item.valid_at || item.created_at).toLocaleDateString(i18n.language)
                              : ""}
                          </span>
                          <span>
                            {item.source?.kind === "chat"
                              ? t("chatDrawer.sourceChat")
                              : item.source?.kind === "note"
                                ? t("chatDrawer.sourceNote")
                                : t("chatDrawer.sourceManual")}
                          </span>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}

              {/* Collapsible Bi-Temporal Superseded History Viewer */}
              <div className="chm-superseded-section">
                <button
                  type="button"
                  className="chm-superseded-toggle"
                  aria-expanded={showSuperseded}
                  data-testid="chat-drawer-superseded-toggle"
                  onClick={() => setShowSuperseded((prev) => !prev)}
                >
                  <span>
                    {t("chatDrawer.supersededToggle", {
                      count: Math.max(supersededCount, supersededMemories.length),
                    })}
                  </span>
                  <Icon name={showSuperseded ? "chevronDown" : "chevronRight"} size={14} />
                </button>

                {showSuperseded && (
                  supersededMemories.length === 0 ? (
                    <p className="chm-empty" data-testid="chat-drawer-superseded-empty">
                      {t("chatDrawer.supersededEmpty")}
                    </p>
                  ) : (
                    <ul className="chm-memory-list" data-testid="chat-drawer-superseded-list">
                      {supersededMemories.map((item) => (
                        <li
                          key={item.id}
                          className="chm-memory-card is-superseded"
                          data-testid="chat-drawer-superseded-card"
                        >
                          <div className="chm-memory-top">
                            <div className="chm-memory-badges">
                              <span className="chm-cat-tag">{categoryLabel(item.category)}</span>
                              <span className="chm-cat-tag is-superseded">
                                {t("chatDrawer.supersededBadge")}
                              </span>
                            </div>
                          </div>
                          <p className="chm-memory-content">{item.content}</p>
                          <div className="chm-memory-foot">
                            <span>
                              {item.invalid_at
                                ? t("chatDrawer.invalidatedAt", {
                                    time: new Date(item.invalid_at).toLocaleDateString(i18n.language),
                                  })
                                : ""}
                            </span>
                          </div>
                        </li>
                      ))}
                    </ul>
                  )
                )}
              </div>
            </div>
          )}
        </div>
      </aside>

      {/* Confirmation-Gated Delete Conversation Dialog (Explicit Cascade Memory Note) */}
      {deleteTarget && (
        <div
          className="chm-confirm-backdrop"
          onClick={() => !deletingSession && setDeleteTarget(null)}
        >
          <div
            className="chm-confirm-dialog"
            role="alertdialog"
            aria-modal="true"
            data-testid="chat-drawer-delete-confirm-dialog"
            onClick={(event) => event.stopPropagation()}
          >
            <h3 className="chm-confirm-title">{t("chatDrawer.deleteConfirmTitle")}</h3>
            <p className="chm-confirm-desc">
              {t("chatDrawer.deleteConfirmBody", {
                title: displaySessionTitle(deleteTarget.title, t),
              })}
            </p>
            <p className="chm-confirm-note" data-testid="chat-drawer-delete-cascade-note">
              {t("chatDrawer.deleteCascadeMemoryNote")}
            </p>
            <div className="chm-confirm-actions">
              <button
                type="button"
                className="chm-btn"
                disabled={deletingSession}
                onClick={() => setDeleteTarget(null)}
              >
                {t("common.cancel")}
              </button>
              <button
                type="button"
                className="chm-btn is-danger"
                data-testid="chat-drawer-delete-confirm-btn"
                disabled={deletingSession}
                onClick={() => void handleConfirmDeleteSession()}
              >
                {deletingSession ? t("chatDrawer.deleting") : t("chatDrawer.deleteAction")}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
