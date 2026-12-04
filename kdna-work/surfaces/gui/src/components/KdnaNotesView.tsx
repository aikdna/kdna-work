import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import { NotesOrganizeModal } from "./NotesOrganizeModal";
import {
  createNote,
  createNoteDomain,
  deleteNote,
  listNotes,
  undoNotesOrganize,
  updateNote,
  type NoteDomain,
  type NoteItem,
  type NotesOrganizeApplyResponse,
  type NotesOrganizeUndoReceipt,
} from "../api/soulMemoryNotes";
import "./KdnaNotesView.css";

export interface NotesStudioSeedPayload {
  startingPath: "materials" | "revise_or_derive";
  domainName?: string;
  noteItems: Array<{
    id: string;
    text: string;
    originalText?: string;
    domainName?: string;
  }>;
  sourceAssetId?: string;
}

export interface KdnaNotesViewProps {
  active?: boolean;
  onStartCreationFromNotes?: (seed: NotesStudioSeedPayload) => void;
  onEmptyChange?: (empty: boolean) => void;
}

const UNDO_WINDOW_SECONDS = 8;

/**
 * Fragmented Notes Home (碎片记录):
 * - Zero-Friction Capture Canopy with domain selector (待归类 default) + on-demand Klein-blue ✓ save.
 * - Domain buckets list, note cards editing `text` while preserving & letting user view immutable `original_text`.
 * - 1-click "从本领域创建/修订 KDNA" handoff passing `noteItems` into Creation Studio.
 * - ✨ AI 一键整理 Modal -> single atomic apply -> 8-Second Reverse Undo Banner.
 */
export function KdnaNotesView({
  active = true,
  onStartCreationFromNotes,
  onEmptyChange,
}: KdnaNotesViewProps) {
  const { t, i18n } = useTranslation();

  const [notes, setNotes] = useState<NoteItem[]>([]);
  const [domains, setDomains] = useState<NoteDomain[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Capture Canopy state
  const [draftText, setDraftText] = useState("");
  const [captureDomainId, setCaptureDomainId] = useState<string>("");
  const [saving, setSaving] = useState(false);

  // Bucket filter state: "all" | "unfiled" | <domain_id>
  const [activeBucket, setActiveBucket] = useState<string>("all");
  const [creatingDomain, setCreatingDomain] = useState(false);
  const [newDomainName, setNewDomainName] = useState("");

  // Per-note edit + immutable original_text viewer
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [editDomainId, setEditDomainId] = useState<string>("");
  const [busyNoteId, setBusyNoteId] = useState<string | null>(null);
  const [expandedOriginals, setExpandedOriginals] = useState<Record<string, boolean>>({});

  // AI Organize Modal + 8-Second Reverse Undo Banner
  const [organizeOpen, setOrganizeOpen] = useState(false);
  const [undoBanner, setUndoBanner] = useState<{
    receipt: NotesOrganizeUndoReceipt;
    secondsLeft: number;
  } | null>(null);
  const [undoing, setUndoing] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await listNotes();
      if (!res.ok) {
        setError(res.error || t("notesView.loadFailed"));
        return;
      }
      setNotes(res.notes);
      setDomains(res.domains);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("notesView.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    if (active) void load();
  }, [active, load]);

  useEffect(() => {
    const onNotesUpdated = () => {
      if (active) void load();
    };
    window.addEventListener("coworker:notes-updated", onNotesUpdated);
    return () => window.removeEventListener("coworker:notes-updated", onNotesUpdated);
  }, [active, load]);

  // 8-Second Reverse Undo countdown timer
  const activeUndoReceiptId = undoBanner?.receipt.receipt_id ?? null;
  useEffect(() => {
    if (!activeUndoReceiptId) return;
    const interval = window.setInterval(() => {
      setUndoBanner((prev) => {
        if (!prev) return null;
        if (prev.secondsLeft <= 1) return null;
        return { ...prev, secondsLeft: prev.secondsLeft - 1 };
      });
    }, 1000);
    return () => window.clearInterval(interval);
  }, [activeUndoReceiptId]);

  const domainMap = useMemo(() => {
    const map = new Map<string, NoteDomain>();
    for (const dom of domains) map.set(dom.id, dom);
    return map;
  }, [domains]);

  const unfiledCount = useMemo(
    () => notes.filter((n) => !n.domain_id).length,
    [notes],
  );

  const countForDomain = useCallback(
    (domainId: string) => notes.filter((n) => n.domain_id === domainId).length,
    [notes],
  );

  const filteredNotes = useMemo(() => {
    if (activeBucket === "all") return notes;
    if (activeBucket === "unfiled") return notes.filter((n) => !n.domain_id);
    return notes.filter((n) => n.domain_id === activeBucket);
  }, [notes, activeBucket]);

  const selectedDomain: NoteDomain | null =
    activeBucket !== "all" && activeBucket !== "unfiled"
      ? domainMap.get(activeBucket) ?? null
      : null;

  const handleCapture = async () => {
    const trimmed = draftText.trim();
    if (!trimmed || saving) return;
    setSaving(true);
    setError(null);
    try {
      const res = await createNote({
        text: trimmed,
        domain_id: captureDomainId || null,
        origin: "notes_home",
      });
      if (!res.ok) {
        setError(res.error || t("notesView.saveFailed"));
        return;
      }
      setDraftText("");
      if (res.note) {
        setNotes((prev) => [res.note!, ...prev.filter((item) => item.id !== res.note!.id)]);
      } else {
        await load();
      }
      if ((res.soul_candidates_added || 0) > 0) {
        window.dispatchEvent(new CustomEvent("coworker:soul-candidates-updated"));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("notesView.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const handleCreateDomain = async () => {
    const name = newDomainName.trim();
    if (!name) return;
    setError(null);
    try {
      const res = await createNoteDomain({ name });
      if (!res.ok) {
        setError(res.error || t("notesView.domainCreateFailed"));
        return;
      }
      setNewDomainName("");
      setCreatingDomain(false);
      if (res.domain) {
        setDomains((prev) => [...prev, res.domain!]);
        setActiveBucket(res.domain.id);
      } else {
        await load();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("notesView.domainCreateFailed"));
    }
  };

  const handleSaveEdit = async (id: string) => {
    const trimmed = editText.trim();
    if (!trimmed || busyNoteId) return;
    setBusyNoteId(id);
    setError(null);
    try {
      const res = await updateNote(id, {
        text: trimmed,
        domain_id: editDomainId || null,
      });
      if (!res.ok) {
        setError(res.error || t("notesView.saveFailed"));
        return;
      }
      setEditingId(null);
      if (res.note) {
        setNotes((prev) => prev.map((item) => (item.id === id ? res.note! : item)));
      } else {
        await load();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("notesView.saveFailed"));
    } finally {
      setBusyNoteId(null);
    }
  };

  const handleDeleteNote = async (id: string) => {
    if (busyNoteId) return;
    setBusyNoteId(id);
    setError(null);
    try {
      const res = await deleteNote(id);
      if (!res.ok) {
        setError(res.error || t("notesView.deleteFailed"));
        return;
      }
      setNotes((prev) => prev.filter((item) => item.id !== id));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("notesView.deleteFailed"));
    } finally {
      setBusyNoteId(null);
    }
  };

  const handleOrganizeApplied = (result: NotesOrganizeApplyResponse) => {
    if (result.notes) setNotes(result.notes);
    if (result.domains) setDomains(result.domains);
    if (!result.notes || !result.domains) void load();
    if (result.receipt?.receipt_id) {
      setUndoBanner({
        receipt: result.receipt,
        secondsLeft: UNDO_WINDOW_SECONDS,
      });
    }
  };

  const handleUndoOrganize = async () => {
    if (!undoBanner || undoing) return;
    setUndoing(true);
    setError(null);
    try {
      const res = await undoNotesOrganize(undoBanner.receipt.receipt_id);
      if (!res.ok) {
        setError(res.error || t("notesOrganize.undoFailed"));
        return;
      }
      setUndoBanner(null);
      if (res.notes) setNotes(res.notes);
      if (res.domains) setDomains(res.domains);
      if (!res.notes || !res.domains) await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("notesOrganize.undoFailed"));
    } finally {
      setUndoing(false);
    }
  };

  const handoffDomainToStudio = (domain: NoteDomain) => {
    if (!onStartCreationFromNotes) return;
    const bucketNotes = notes.filter((n) => n.domain_id === domain.id);
    onStartCreationFromNotes({
      startingPath: domain.aligned_asset_id ? "revise_or_derive" : "materials",
      domainName: domain.name,
      noteItems: bucketNotes.map((n) => ({
        id: n.id,
        text: n.text,
        originalText: n.original_text,
        domainName: domain.name,
      })),
      ...(domain.aligned_asset_id ? { sourceAssetId: domain.aligned_asset_id } : {}),
    });
  };

  const handoffNoteToStudio = (note: NoteItem) => {
    if (!onStartCreationFromNotes) return;
    const dom = note.domain_id ? domainMap.get(note.domain_id) : null;
    onStartCreationFromNotes({
      startingPath: dom?.aligned_asset_id ? "revise_or_derive" : "materials",
      domainName: dom?.name,
      noteItems: [
        {
          id: note.id,
          text: note.text,
          originalText: note.original_text,
          domainName: dom?.name,
        },
      ],
      ...(dom?.aligned_asset_id ? { sourceAssetId: dom.aligned_asset_id } : {}),
    });
  };

  const hasDraft = draftText.trim().length > 0;
  const isEmptyHome = notes.length === 0 && domains.length === 0 && !error && !creatingDomain;

  useEffect(() => {
    onEmptyChange?.(isEmptyHome);
  }, [isEmptyHome, onEmptyChange]);

  return (
    <section className={`knotes-page${isEmptyHome ? " is-empty" : ""}`} data-testid="kdna-notes-view">
      {/* Header */}
      <header className="knotes-head">
        <div>
          <h1 className="knotes-title">{t("kdnaSpace.notesTitle")}</h1>
          <p className="knotes-sub">{t("kdnaSpace.notesSub")}</p>
        </div>
        <div className="knotes-head-actions">
          <button
            type="button"
            className="knotes-btn is-ai"
            data-testid="notes-ai-organize-btn"
            disabled={notes.length === 0}
            onClick={() => setOrganizeOpen(true)}
          >
            <Icon name="sparkle" size={14} />
            <span>{t("notesOrganize.triggerBtn")}</span>
          </button>
        </div>
      </header>

      {/* 8-Second Reverse Undo Banner */}
      {undoBanner && (
        <div
          className="knotes-undo-banner"
          role="status"
          data-testid="notes-organize-undo-banner"
        >
          <div className="knotes-undo-info">
            <Icon name="sparkle" size={14} />
            <span>
              {t("notesOrganize.undoBannerText", {
                moved: undoBanner.receipt.moved_note_count,
                created: undoBanner.receipt.created_domain_count,
              })}
            </span>
            <span className="knotes-undo-timer" data-testid="notes-organize-undo-countdown">
              {undoBanner.secondsLeft}s
            </span>
          </div>
          <div className="knotes-undo-actions">
            <button
              type="button"
              className="knotes-btn is-primary"
              data-testid="notes-organize-undo-btn"
              disabled={undoing}
              onClick={() => void handleUndoOrganize()}
            >
              {undoing ? t("notesOrganize.undoing") : t("notesOrganize.undoAction")}
            </button>
            <button
              type="button"
              className="knotes-btn is-ghost"
              aria-label={t("common.close")}
              onClick={() => setUndoBanner(null)}
            >
              <Icon name="x" size={14} />
            </button>
          </div>
        </div>
      )}

      {/* Zero-Friction Capture Canopy */}
      <form
        className="knotes-canopy"
        data-testid="kdna-notes-canopy"
        onSubmit={(event) => {
          event.preventDefault();
          void handleCapture();
        }}
      >
        <textarea
          className="knotes-canopy-input"
          placeholder={t("kdnaSpace.notesPlaceholder")}
          aria-label={t("kdnaSpace.notesPlaceholder")}
          value={draftText}
          disabled={saving}
          data-testid="kdna-notes-input"
          onChange={(event) => setDraftText(event.target.value)}
          onKeyDown={(event) => {
            if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
              event.preventDefault();
              void handleCapture();
            }
          }}
        />
        <div className="knotes-canopy-bar">
          <div className="knotes-canopy-left">
            <select
              className="knotes-select"
              aria-label={t("notesView.domainSelectAria")}
              data-testid="kdna-notes-domain-select"
              value={captureDomainId}
              onChange={(event) => setCaptureDomainId(event.target.value)}
            >
              <option value="">{t("notesView.unfiledBucket")}</option>
              {domains.map((dom) => (
                <option key={dom.id} value={dom.id}>
                  {dom.name}
                </option>
              ))}
            </select>
            <span className="knotes-sub">{t("notesView.canopyHint")}</span>
          </div>
          <button
            type="submit"
            className={`knotes-save-check${hasDraft ? " is-ready" : ""}`}
            disabled={!hasDraft || saving}
            aria-label={t("kdnaSpace.notesSave")}
            data-testid="kdna-notes-save"
          >
            <span aria-hidden="true">✓</span>
            <span>{saving ? t("notesView.saving") : t("kdnaSpace.notesSave")}</span>
          </button>
        </div>
      </form>

      {error && (
        <div className="knotes-error" role="alert" data-testid="kdna-notes-error">
          {error}
        </div>
      )}

      {/* Domain Buckets Strip */}
      <div className="knotes-buckets" role="tablist" aria-label={t("notesView.bucketsAria")}>
        <button
          type="button"
          role="tab"
          aria-selected={activeBucket === "all"}
          className={`knotes-bucket-pill${activeBucket === "all" ? " is-active" : ""}`}
          data-testid="notes-bucket-all"
          onClick={() => setActiveBucket("all")}
        >
          <span>{t("notesView.allBucket")}</span>
          <span className="knotes-bucket-count">{notes.length}</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeBucket === "unfiled"}
          className={`knotes-bucket-pill${activeBucket === "unfiled" ? " is-active" : ""}`}
          data-testid="notes-bucket-unfiled"
          onClick={() => setActiveBucket("unfiled")}
        >
          <span>{t("notesView.unfiledBucket")}</span>
          <span className="knotes-bucket-count">{unfiledCount}</span>
        </button>
        {domains.map((dom) => (
          <button
            key={dom.id}
            type="button"
            role="tab"
            aria-selected={activeBucket === dom.id}
            className={`knotes-bucket-pill${activeBucket === dom.id ? " is-active" : ""}`}
            data-testid={`notes-bucket-${dom.id}`}
            onClick={() => setActiveBucket(dom.id)}
          >
            <span>{dom.name}</span>
            <span className="knotes-bucket-count">{countForDomain(dom.id)}</span>
          </button>
        ))}

        {creatingDomain ? (
          <div className="knotes-new-domain-inline">
            <input
              type="text"
              className="knotes-input"
              data-testid="notes-new-domain-input"
              placeholder={t("notesView.newDomainPlaceholder")}
              value={newDomainName}
              autoFocus
              onChange={(event) => setNewDomainName(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") void handleCreateDomain();
                if (event.key === "Escape") setCreatingDomain(false);
              }}
            />
            <button
              type="button"
              className="knotes-btn is-primary"
              data-testid="notes-new-domain-submit"
              disabled={!newDomainName.trim()}
              onClick={() => void handleCreateDomain()}
            >
              {t("common.save")}
            </button>
            <button
              type="button"
              className="knotes-btn"
              onClick={() => {
                setCreatingDomain(false);
                setNewDomainName("");
              }}
            >
              {t("common.cancel")}
            </button>
          </div>
        ) : (
          <button
            type="button"
            className="knotes-btn is-ghost"
            data-testid="notes-add-domain-btn"
            onClick={() => setCreatingDomain(true)}
          >
            <Icon name="plus" size={13} />
            <span>{t("notesView.newDomainBtn")}</span>
          </button>
        )}
      </div>

      {/* Selected Domain Action Bar -> 1-click Handoff to Creation Studio */}
      {selectedDomain && (
        <div className="knotes-bucket-banner" data-testid="notes-domain-banner">
          <div>
            <h2 className="knotes-bucket-banner-title">{selectedDomain.name}</h2>
            <p className="knotes-sub">
              {t("notesView.domainBannerCount", { count: filteredNotes.length })}
            </p>
          </div>
          {onStartCreationFromNotes && (
            <button
              type="button"
              className="knotes-btn is-primary"
              data-testid="notes-domain-to-studio"
              disabled={filteredNotes.length === 0}
              onClick={() => handoffDomainToStudio(selectedDomain)}
            >
              <Icon name="sparkle" size={14} />
              <span>{t("notesView.createOrReviseKdna")}</span>
            </button>
          )}
        </div>
      )}

      {/* Notes List */}
      {loading && notes.length === 0 ? (
        <div className="knotes-empty">{t("common.loading")}</div>
      ) : filteredNotes.length === 0 ? (
        <div className="knotes-empty" data-testid="kdna-notes-empty">
          {t("kdnaSpace.notesEmpty")}
        </div>
      ) : (
        <ul className="knotes-list" data-testid="kdna-notes-list">
          {filteredNotes.map((note) => {
            const dom = note.domain_id ? domainMap.get(note.domain_id) : null;
            const isEditing = editingId === note.id;
            const isBusy = busyNoteId === note.id;
            const hasBeenEdited = note.original_text && note.original_text !== note.text;
            const showingOriginal = Boolean(expandedOriginals[note.id]);

            return (
              <li
                key={note.id}
                className="knotes-card"
                data-testid="kdna-note-item"
                data-note-id={note.id}
              >
                {isEditing ? (
                  <div className="knotes-edit-box">
                    <textarea
                      className="knotes-edit-textarea"
                      data-testid="notes-item-edit-input"
                      value={editText}
                      onChange={(event) => setEditText(event.target.value)}
                    />
                    <div className="knotes-canopy-bar">
                      <select
                        className="knotes-select"
                        aria-label={t("notesView.domainSelectAria")}
                        value={editDomainId}
                        onChange={(event) => setEditDomainId(event.target.value)}
                      >
                        <option value="">{t("notesView.unfiledBucket")}</option>
                        {domains.map((d) => (
                          <option key={d.id} value={d.id}>
                            {d.name}
                          </option>
                        ))}
                      </select>
                      <div className="knotes-head-actions">
                        <button
                          type="button"
                          className="knotes-btn"
                          disabled={isBusy}
                          onClick={() => setEditingId(null)}
                        >
                          {t("common.cancel")}
                        </button>
                        <button
                          type="button"
                          className="knotes-btn is-primary"
                          data-testid="notes-item-edit-save"
                          disabled={!editText.trim() || isBusy}
                          onClick={() => void handleSaveEdit(note.id)}
                        >
                          {t("common.save")}
                        </button>
                      </div>
                    </div>
                  </div>
                ) : (
                  <>
                    <p className="knotes-card-text">{note.text}</p>
                    {showingOriginal && (
                      <div className="knotes-original-box" data-testid="notes-original-text">
                        <span className="knotes-original-label">
                          {t("notesView.immutableOriginalLabel")}
                        </span>
                        <span>{note.original_text}</span>
                      </div>
                    )}
                    <div className="knotes-card-foot">
                      <div className="knotes-card-meta">
                        <span className={`knotes-tag${dom ? " is-domain" : ""}`}>
                          {dom ? dom.name : t("notesView.unfiledBucket")}
                        </span>
                        {note.created_at && (
                          <time>{new Date(note.created_at).toLocaleString(i18n.language)}</time>
                        )}
                        {hasBeenEdited && (
                          <span className="knotes-tag">{t("notesView.editedTag")}</span>
                        )}
                      </div>
                      <div className="knotes-card-actions">
                        {note.original_text && (
                          <button
                            type="button"
                            className="knotes-btn is-ghost"
                            data-testid="notes-view-original"
                            onClick={() =>
                              setExpandedOriginals((prev) => ({
                                ...prev,
                                [note.id]: !prev[note.id],
                              }))
                            }
                          >
                            {showingOriginal
                              ? t("notesView.hideOriginal")
                              : t("notesView.viewOriginal")}
                          </button>
                        )}
                        {onStartCreationFromNotes && (
                          <button
                            type="button"
                            className="knotes-btn is-ghost"
                            data-testid="notes-item-to-studio"
                            onClick={() => handoffNoteToStudio(note)}
                          >
                            {t("kdnaSpace.notesToStudio")}
                          </button>
                        )}
                        <button
                          type="button"
                          className="knotes-btn is-ghost"
                          data-testid="notes-item-edit"
                          disabled={isBusy}
                          onClick={() => {
                            setEditingId(note.id);
                            setEditText(note.text);
                            setEditDomainId(note.domain_id || "");
                          }}
                        >
                          {t("notesView.editAction")}
                        </button>
                        <button
                          type="button"
                          className="knotes-btn is-ghost"
                          data-testid="notes-item-delete"
                          disabled={isBusy}
                          onClick={() => void handleDeleteNote(note.id)}
                        >
                          {t("kdnaSpace.notesDelete")}
                        </button>
                      </div>
                    </div>
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {/* ✨ AI 一键整理 Modal */}
      <NotesOrganizeModal
        open={organizeOpen}
        notes={notes}
        domains={domains}
        onClose={() => setOrganizeOpen(false)}
        onApplied={handleOrganizeApplied}
      />
    </section>
  );
}
