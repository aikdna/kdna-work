import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import {
  applyNotesOrganize,
  previewNotesOrganize,
  type NoteDomain,
  type NoteItem,
  type NotesOrganizeApplyResponse,
  type NotesOrganizePreviewResponse,
} from "../api/soulMemoryNotes";

export interface NotesOrganizeModalProps {
  open: boolean;
  notes: NoteItem[];
  domains: NoteDomain[];
  onClose: () => void;
  onApplied: (result: NotesOrganizeApplyResponse) => void;
}

/**
 * ✨ AI 一键整理 Modal:
 * 1. Real-time analyzing step indicator while calling POST /v1/notes/organize/preview.
 * 2. Grouped Preview:
 *    - Existing Domains (with per-note checkboxes)
 *    - Suggested New Domains (with KDNA rationale, inline rename, inline reassign to existing domain, per-note checkboxes)
 *    - Collapsed Kept Unfiled section (explicit first-class unfiled explanation)
 * 3. Single atomic Apply calling POST /v1/notes/organize/apply returning an undo receipt for the 8-second Undo banner.
 */
export function NotesOrganizeModal({
  open,
  notes,
  domains,
  onClose,
  onApplied,
}: NotesOrganizeModalProps) {
  const { t } = useTranslation();

  const [phase, setPhase] = useState<"analyzing" | "preview" | "error">("analyzing");
  const [analyzeStep, setAnalyzeStep] = useState<0 | 1 | 2>(0);
  const [preview, setPreview] = useState<NotesOrganizePreviewResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [applying, setApplying] = useState(false);

  // Per-note selection state
  const [selectedExisting, setSelectedExisting] = useState<Record<string, boolean>>({});
  const [selectedNewNotes, setSelectedNewNotes] = useState<Record<string, boolean>>({});
  const [newDomainNames, setNewDomainNames] = useState<Record<string, string>>({});
  // Reassign a suggested new domain into an existing domain ID ("" means create new domain)
  const [newDomainReassign, setNewDomainReassign] = useState<Record<string, string>>({});

  const noteById = useMemo(() => {
    const map = new Map<string, NoteItem>();
    for (const note of notes) map.set(note.id, note);
    return map;
  }, [notes]);

  const runPreview = useCallback(async () => {
    setPhase("analyzing");
    setAnalyzeStep(0);
    setError(null);
    setPreview(null);

    const step1 = window.setTimeout(() => setAnalyzeStep(1), 220);
    const step2 = window.setTimeout(() => setAnalyzeStep(2), 480);

    try {
      const res = await previewNotesOrganize();
      window.clearTimeout(step1);
      window.clearTimeout(step2);
      if (!res.ok) {
        setError(res.error || t("notesOrganize.previewFailed"));
        setPhase("error");
        return;
      }

      const nextExisting: Record<string, boolean> = {};
      for (const group of res.existing_assignments) {
        for (const nid of group.note_ids) {
          nextExisting[`${group.domain_id}::${nid}`] = true;
        }
      }
      const nextNewNotes: Record<string, boolean> = {};
      const nextNames: Record<string, string> = {};
      const nextReassign: Record<string, string> = {};
      for (const proposal of res.new_domains) {
        nextNames[proposal.temp_id] = proposal.name;
        nextReassign[proposal.temp_id] = "";
        for (const nid of proposal.note_ids) {
          nextNewNotes[`${proposal.temp_id}::${nid}`] = true;
        }
      }

      setSelectedExisting(nextExisting);
      setSelectedNewNotes(nextNewNotes);
      setNewDomainNames(nextNames);
      setNewDomainReassign(nextReassign);
      setPreview(res);
      setPhase("preview");
    } catch (err) {
      window.clearTimeout(step1);
      window.clearTimeout(step2);
      setError(err instanceof Error ? err.message : t("notesOrganize.previewFailed"));
      setPhase("error");
    }
  }, [t]);

  useEffect(() => {
    if (open) {
      void runPreview();
    }
  }, [open, runPreview]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !applying) onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, applying, onClose]);

  const applyPayload = useMemo(() => {
    if (!preview) {
      return { existing_assignments: [], new_domains: [], totalSelected: 0 };
    }
    const existingMap = new Map<string, string[]>();
    const addToExisting = (domainId: string, nid: string) => {
      const list = existingMap.get(domainId);
      if (list) {
        if (!list.includes(nid)) list.push(nid);
      } else {
        existingMap.set(domainId, [nid]);
      }
    };

    for (const group of preview.existing_assignments) {
      for (const nid of group.note_ids) {
        if (selectedExisting[`${group.domain_id}::${nid}`]) {
          addToExisting(group.domain_id, nid);
        }
      }
    }

    const newDomainsOut: Array<{
      temp_id?: string;
      name: string;
      aligned_asset_id?: string | null;
      note_ids: string[];
    }> = [];

    for (const proposal of preview.new_domains) {
      const picked = proposal.note_ids.filter(
        (nid) => selectedNewNotes[`${proposal.temp_id}::${nid}`],
      );
      if (!picked.length) continue;
      const targetExistingId = newDomainReassign[proposal.temp_id] || "";
      if (targetExistingId) {
        for (const nid of picked) addToExisting(targetExistingId, nid);
      } else {
        const name = (newDomainNames[proposal.temp_id] ?? proposal.name).trim() || proposal.name;
        newDomainsOut.push({
          temp_id: proposal.temp_id,
          name,
          aligned_asset_id: proposal.aligned_asset_id ?? null,
          note_ids: picked,
        });
      }
    }

    const existingOut = [...existingMap.entries()].map(([domain_id, note_ids]) => ({
      domain_id,
      note_ids,
    }));
    const totalSelected =
      existingOut.reduce((sum, item) => sum + item.note_ids.length, 0) +
      newDomainsOut.reduce((sum, item) => sum + item.note_ids.length, 0);

    return {
      existing_assignments: existingOut,
      new_domains: newDomainsOut,
      totalSelected,
    };
  }, [preview, selectedExisting, selectedNewNotes, newDomainNames, newDomainReassign]);

  if (!open) return null;

  const handleApply = async () => {
    if (applying || applyPayload.totalSelected === 0) return;
    setApplying(true);
    setError(null);
    try {
      const res = await applyNotesOrganize({
        existing_assignments: applyPayload.existing_assignments,
        new_domains: applyPayload.new_domains,
      });
      if (!res.ok) {
        setError(res.error || t("notesOrganize.applyFailed"));
        return;
      }
      onApplied(res);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("notesOrganize.applyFailed"));
    } finally {
      setApplying(false);
    }
  };

  const noteSnippet = (noteId: string): string => {
    const note = noteById.get(noteId);
    if (!note) return noteId;
    return note.text.length > 140 ? `${note.text.slice(0, 140)}…` : note.text;
  };

  const hasAnyProposals =
    Boolean(preview?.existing_assignments.length) || Boolean(preview?.new_domains.length);

  return (
    <div className="knotes-modal-backdrop" onClick={() => !applying && onClose()}>
      <div
        className="knotes-modal"
        role="dialog"
        aria-modal="true"
        aria-label={t("notesOrganize.modalTitle")}
        data-testid="notes-organize-modal"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="knotes-modal-head">
          <h2 className="knotes-modal-title">
            <Icon name="sparkle" size={16} />
            <span>{t("notesOrganize.modalTitle")}</span>
          </h2>
          <button
            type="button"
            className="knotes-btn is-ghost"
            aria-label={t("common.close")}
            disabled={applying}
            onClick={onClose}
          >
            <Icon name="x" size={15} />
          </button>
        </header>

        <div className="knotes-modal-body">
          {phase === "analyzing" && (
            <div data-testid="notes-organize-analyzing">
              <p className="knotes-sub">{t("notesOrganize.analyzingIntro")}</p>
              <ol className="knotes-steps-list mt-3">
                <li className={`knotes-step-row${analyzeStep === 0 ? " is-active" : " is-done"}`}>
                  <span>{analyzeStep > 0 ? "✓" : "•"}</span>
                  <span>{t("notesOrganize.stepReadAnchors")}</span>
                </li>
                <li
                  className={`knotes-step-row${
                    analyzeStep === 1 ? " is-active" : analyzeStep > 1 ? " is-done" : ""
                  }`}
                >
                  <span>{analyzeStep > 1 ? "✓" : "•"}</span>
                  <span>{t("notesOrganize.stepAlignAssets")}</span>
                </li>
                <li className={`knotes-step-row${analyzeStep === 2 ? " is-active" : ""}`}>
                  <span>•</span>
                  <span>{t("notesOrganize.stepBuildProposal")}</span>
                </li>
              </ol>
            </div>
          )}

          {phase === "error" && (
            <div className="knotes-error" role="alert" data-testid="notes-organize-error">
              <p>{error || t("notesOrganize.previewFailed")}</p>
              <button type="button" className="knotes-btn mt-2" onClick={() => void runPreview()}>
                {t("common.retry")}
              </button>
            </div>
          )}

          {phase === "preview" && preview && (
            <div data-testid="notes-organize-preview" className="flex flex-col gap-4">
              {error && (
                <div className="knotes-error" role="alert">
                  {error}
                </div>
              )}

              <p className="knotes-sub">
                {t("notesOrganize.previewSummary", { count: preview.total_considered })}
                {preview.used_llm === false && preview.fallback_reason
                  ? ` · ${t("notesOrganize.fallbackNote")}`
                  : ""}
              </p>

              {!hasAnyProposals && (
                <div className="knotes-empty" data-testid="notes-organize-no-changes">
                  {t("notesOrganize.noProposals")}
                </div>
              )}

              {/* Group 1: Existing Domains */}
              {preview.existing_assignments.length > 0 && (
                <section data-testid="notes-organize-existing-section">
                  <h3 className="knotes-org-section-title">
                    {t("notesOrganize.existingSectionTitle")}
                  </h3>
                  <div className="flex flex-col gap-3">
                    {preview.existing_assignments.map((group) => (
                      <div key={group.domain_id} className="knotes-org-group">
                        <div className="knotes-org-group-head">
                          <strong>{group.domain_name}</strong>
                          <span className="knotes-tag is-domain">
                            {t("notesOrganize.noteCount", { count: group.note_ids.length })}
                          </span>
                        </div>
                        {group.rationale && (
                          <p className="knotes-org-rationale">{group.rationale}</p>
                        )}
                        <ul className="knotes-org-notes">
                          {group.note_ids.map((nid) => {
                            const key = `${group.domain_id}::${nid}`;
                            return (
                              <li key={nid}>
                                <label className="knotes-org-note-row">
                                  <input
                                    type="checkbox"
                                    checked={Boolean(selectedExisting[key])}
                                    data-testid="notes-organize-existing-checkbox"
                                    onChange={(event) =>
                                      setSelectedExisting((prev) => ({
                                        ...prev,
                                        [key]: event.target.checked,
                                      }))
                                    }
                                  />
                                  <span>{noteSnippet(nid)}</span>
                                </label>
                              </li>
                            );
                          })}
                        </ul>
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {/* Group 2: Suggested New Domains with KDNA Rationale + Inline Rename / Reassign */}
              {preview.new_domains.length > 0 && (
                <section data-testid="notes-organize-new-section">
                  <h3 className="knotes-org-section-title">
                    {t("notesOrganize.newSectionTitle")}
                  </h3>
                  <div className="flex flex-col gap-3">
                    {preview.new_domains.map((proposal) => {
                      const reassignedTo = newDomainReassign[proposal.temp_id] || "";
                      return (
                        <div
                          key={proposal.temp_id}
                          className="knotes-org-group"
                          data-testid="notes-organize-new-group"
                        >
                          <div className="knotes-org-group-head">
                            <input
                              type="text"
                              className="knotes-input"
                              aria-label={t("notesOrganize.renameDomainAria")}
                              data-testid="notes-organize-new-name-input"
                              disabled={Boolean(reassignedTo)}
                              value={newDomainNames[proposal.temp_id] ?? proposal.name}
                              onChange={(event) =>
                                setNewDomainNames((prev) => ({
                                  ...prev,
                                  [proposal.temp_id]: event.target.value,
                                }))
                              }
                            />
                            <div className="flex flex-wrap items-center gap-2">
                              {proposal.aligned_asset_title && (
                                <span className="knotes-tag is-domain">
                                  {t("notesOrganize.alignedAsset", {
                                    title: proposal.aligned_asset_title,
                                  })}
                                </span>
                              )}
                              {domains.length > 0 && (
                                <select
                                  className="knotes-select"
                                  aria-label={t("notesOrganize.reassignAria")}
                                  data-testid="notes-organize-new-reassign"
                                  value={reassignedTo}
                                  onChange={(event) =>
                                    setNewDomainReassign((prev) => ({
                                      ...prev,
                                      [proposal.temp_id]: event.target.value,
                                    }))
                                  }
                                >
                                  <option value="">{t("notesOrganize.createAsNew")}</option>
                                  {domains.map((dom) => (
                                    <option key={dom.id} value={dom.id}>
                                      {t("notesOrganize.reassignToExisting", { name: dom.name })}
                                    </option>
                                  ))}
                                </select>
                              )}
                            </div>
                          </div>
                          {proposal.rationale && (
                            <p className="knotes-org-rationale">{proposal.rationale}</p>
                          )}
                          <ul className="knotes-org-notes">
                            {proposal.note_ids.map((nid) => {
                              const key = `${proposal.temp_id}::${nid}`;
                              return (
                                <li key={nid}>
                                  <label className="knotes-org-note-row">
                                    <input
                                      type="checkbox"
                                      checked={Boolean(selectedNewNotes[key])}
                                      data-testid="notes-organize-new-note-checkbox"
                                      onChange={(event) =>
                                        setSelectedNewNotes((prev) => ({
                                          ...prev,
                                          [key]: event.target.checked,
                                        }))
                                      }
                                    />
                                    <span>{noteSnippet(nid)}</span>
                                  </label>
                                </li>
                              );
                            })}
                          </ul>
                        </div>
                      );
                    })}
                  </div>
                </section>
              )}

              {/* Group 3: Collapsed Kept Unfiled */}
              {preview.keep_unfiled.length > 0 && (
                <details
                  className="knotes-unfiled-details"
                  data-testid="notes-organize-unfiled-section"
                >
                  <summary data-testid="notes-organize-unfiled-toggle">
                    {t("notesOrganize.keepUnfiledSummary", {
                      count: preview.keep_unfiled.length,
                    })}
                  </summary>
                  <ul className="knotes-unfiled-list">
                    {preview.keep_unfiled.map((item) => (
                      <li key={item.note_id} className="knotes-unfiled-item">
                        <span>{noteSnippet(item.note_id)}</span>
                        {item.reason && (
                          <span className="knotes-unfiled-reason">{item.reason}</span>
                        )}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </div>
          )}
        </div>

        <footer className="knotes-modal-footer">
          <span className="knotes-sub">
            {phase === "preview"
              ? t("notesOrganize.selectedCount", { count: applyPayload.totalSelected })
              : ""}
          </span>
          <div className="knotes-head-actions">
            <button
              type="button"
              className="knotes-btn"
              disabled={applying}
              onClick={onClose}
            >
              {t("common.cancel")}
            </button>
            <button
              type="button"
              className="knotes-btn is-primary"
              data-testid="notes-organize-apply-btn"
              disabled={phase !== "preview" || applyPayload.totalSelected === 0 || applying}
              onClick={() => void handleApply()}
            >
              {applying
                ? t("notesOrganize.applying")
                : t("notesOrganize.applyAction", { count: applyPayload.totalSelected })}
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
}
