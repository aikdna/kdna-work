import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { libraryNativeRead, type LibraryAssetEntry, type RealSaveResult } from "../api";
import type { RealSaveReceipt, StudioDocument, StudioReplacementLimit, StudioRevisionDocument, StudioSession } from "./KdnaStudioTypes";
import { Icon } from "./Icon";
import { LineIllustration } from "./LineIllustration";
import { entryFromReceipt, isNewerVersion, nextRevisionVersion, receiptFromResult } from "./KdnaRealSave";

type SavedView = { receipt: RealSaveReceipt; entry: LibraryAssetEntry; notes?: string[] };
type ReplacementDraft = StudioReplacementLimit & { scope: string };
type WithdrawalCatalog =
  | { status: "closed" | "loading" | "error" }
  | { status: "ready"; rows: Array<{ judgment_id: string; focus?: string }> };
const replacementFields = [
  ["scope", "kdnaStudio.replacementScope"],
  ["trigger", "kdnaStudio.replacementTrigger"],
  ["limit", "kdnaStudio.replacementUsualLimit"],
  ["replacement", "kdnaStudio.replacementNewLimit"],
] as const;

function initialVersion(versions: StudioDocument[]): string {
  const latest = versions.find((doc) => doc.stage === "saved" && !doc.realSave);
  const major = latest ? Number.parseInt(latest.version) || 1 : 1;
  let minor = latest ? (Number.parseInt(latest.version.split(".")[1]) || 0) + 1 : 0;
  const occupied = new Set(
    versions.filter((doc) => !doc.realSave).map((doc) => doc.version),
  );
  while (occupied.has(`${major}.${minor}`)) minor += 1;
  return `${major}.${minor}`;
}

/**
 * The only save panel that can report success. It calls the real author-create
 * path; a preview/library success is never manufactured from local state.
 */
export function KdnaRealSavePanel({
  session,
  versions,
  onSave,
  onRevise,
  onSavePersonal,
  onReadReal,
  onClose,
  resetKey = 0,
}: {
  session: StudioSession;
  versions: StudioDocument[];
  onSave: (doc: StudioDocument) => Promise<RealSaveResult>;
  onRevise: (doc: StudioRevisionDocument, note: string) => Promise<RealSaveResult>;
  onSavePersonal?: (doc: StudioDocument) => void;
  onReadReal: (entry: LibraryAssetEntry) => void;
  onClose: () => void;
  resetKey?: number;
}) {
  const { t } = useTranslation();
  const existing = session.document.realSave;
  const [realSaved, setRealSaved] = useState<SavedView | null>(
    existing
      ? { receipt: existing, entry: entryFromReceipt(existing, session.document), notes: existing.mapping_notes }
      : null,
  );
  const [saveTitle, setSaveTitle] = useState(session.document.title);
  const [saveDomain, setSaveDomain] = useState(
    session.document.domains?.join("、") || session.document.domain,
  );
  const [saveVersion, setSaveVersion] = useState(() => initialVersion(versions));
  const [saveNote, setSaveNote] = useState("");
  const [saveError, setSaveError] = useState("");
  const [saveOptionsOpen, setSaveOptionsOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [revising, setRevising] = useState(false);
  const [revisionTitle, setRevisionTitle] = useState(session.document.title);
  const [revisionVersion, setRevisionVersion] = useState(() =>
    nextRevisionVersion(existing?.version || "1.0.0"),
  );
  const [revisionNote, setRevisionNote] = useState("");
  const [revisionError, setRevisionError] = useState("");
  const [revisionNotes, setRevisionNotes] = useState<string[]>([]);
  const [replacementEdits, setReplacementEdits] = useState(() => new Map<string, ReplacementDraft>());
  const [withdrawalCatalog, setWithdrawalCatalog] = useState<WithdrawalCatalog>({ status: "closed" });
  const [withdrawals, setWithdrawals] = useState<string[]>([]);
  const [withdrawalConfirmed, setWithdrawalConfirmed] = useState(false);
  const withdrawalRequest = useRef(0);
  const hasMaterials = session.materials.length > 0;
  // A session that already has a real receipt must never re-render the create
  // form, even if this panel's local success state was reset by a remount.
  const savedView: SavedView | null = realSaved ?? (
    session.document.realSave
      ? {
          receipt: session.document.realSave,
          entry: entryFromReceipt(session.document.realSave, session.document),
          notes: session.document.realSave.mapping_notes,
        }
      : null
  );

  // Switching to Materials and back must not discard an unsaved version form;
  // only an explicit cancel/close resets it. The parent bumps resetKey then.
  useEffect(() => {
    setSaveTitle(session.document.title);
    setSaveDomain(session.document.domains?.join("、") || session.document.domain);
    setSaveVersion(initialVersion(versions));
    setSaveNote("");
    setSaveError("");
    setSaveOptionsOpen(false);
    setSaving(false);
    setRevising(false);
    setRevisionTitle(session.document.title);
    setRevisionVersion(nextRevisionVersion(session.document.realSave?.version || "1.0.0"));
    setRevisionNote("");
    setRevisionError("");
    setRevisionNotes([]);
    setReplacementEdits(new Map());
    resetWithdrawal();
    const receipt = session.document.realSave;
    setRealSaved(
      receipt
        ? { receipt, entry: entryFromReceipt(receipt, session.document), notes: receipt.mapping_notes }
        : null,
    );
  }, [resetKey]);

  const errorFor = (result: RealSaveResult): string => {
    switch (result.code) {
      case "KDNA_WORK_REVISION_REQUIRED":
        return t("kdnaStudio.errorRevisionRequired");
      case "KDNA_WORK_REVISION_BASE_MISMATCH":
        return t("kdnaStudio.errorRevisionBaseMismatch");
      case "KDNA_WORK_REVISION_SOURCE_OPEN_FAILED":
        return t("kdnaStudio.errorRevisionSourceOpen");
      case "KDNA_WORK_REVISION_PACK_FAILED":
        return t("kdnaStudio.errorRevisionPack");
      case "KDNA_WORK_REVISION_VERSION_NOT_NEW":
        return t("kdnaStudio.errorRevisionVersionNotNew");
      case "KDNA_WORK_REVISION_NO_CHANGES":
        return t("kdnaStudio.errorRevisionNoChanges");
      case "KDNA_WORK_REVISION_ORIGINAL_CHANGED":
        return t("kdnaStudio.errorRevisionOriginalChanged");
      case "KDNA_WORK_INSTALL_MISMATCH":
        return t("kdnaStudio.errorInstallMismatch");
      case "KDNA_WORK_ATTACHMENTS_UNSUPPORTED":
        return t("kdnaStudio.materialsUnsupported", { count: session.materials.length });
      case "KDNA_WORK_VERSION_COLLISION":
        return t("kdnaStudio.errorVersionCollision");
      case "KDNA_WORK_CLI_UNAVAILABLE":
        return t("kdnaStudio.errorCliUnavailable");
      case "KDNA_WORK_BACKEND_UNAVAILABLE":
        return t("kdnaStudio.errorBackendUnavailable");
      case "KDNA_WORK_SAVE_IN_PROGRESS":
        return t("kdnaStudio.errorSaveInProgress");
      case "KDNA_WORK_ENTRY_MISSING":
        return t("kdnaStudio.errorEntryMissing");
      case "KDNA_AUTHORING_REPLACEMENT_LIMIT_INVALID":
        return t("kdnaStudio.replacementIncomplete");
      case "KDNA_AUTHORING_REPLACEMENT_LIMIT_SOURCE_REQUIRED":
        return t("kdnaStudio.replacementSourceRequired");
      case "KDNA_AUTHORING_REPLACEMENT_LIMIT_CONFLICT":
        return t("kdnaStudio.replacementConflict");
      case "KDNA_REVISION_WITHDRAWAL_REFERENCED":
        return t("kdnaStudio.withdrawalReferenced");
      case "KDNA_REVISION_WITHDRAWAL_HISTORY_REFERENCE":
        return t("kdnaStudio.withdrawalHistory");
      case "KDNA_REVISION_WITHDRAWAL_EMPTY":
        return t("kdnaStudio.withdrawalEmpty");
      case "KDNA_REVISION_WITHDRAWAL_UNKNOWN":
      case "KDNA_REVISION_WITHDRAWAL_INVALID":
        return t("kdnaStudio.withdrawalCatalogChanged");
      case "KDNA_REVISION_WITHDRAWAL_UNSUPPORTED":
        return t("kdnaStudio.withdrawalUnsupported");
      case "KDNA_WORK_INSTALL_PARTIAL": {
        const coordinate = result.entry
          ? ` ${result.entry.asset_id} · v${result.entry.version}`
          : "";
        return `${t("kdnaStudio.errorPartialInstall")}${coordinate}`;
      }
      default:
        return result.code
          ? `${t("kdnaStudio.errorGeneric")} (${result.code})`
          : result.error || t("kdnaStudio.errorGeneric");
    }
  };

  const setReplacementEdit = (id: string, edit: ReplacementDraft | undefined) => {
    setReplacementEdits((current) => {
      const next = new Map(current);
      if (edit) next.set(id, edit);
      else next.delete(id);
      return next;
    });
    setSaveError("");
    setRevisionError("");
  };
  const activeIssues = revising ? session.document.issues.filter((issue) => !withdrawals.includes(issue.id)) : session.document.issues;
  const requiresReplacementFields = activeIssues.some((issue) => {
    const edit = replacementEdits.get(issue.id);
    return edit && replacementFields.some(([field]) => !edit[field].trim());
  });
  const formIssues = () => activeIssues.map((issue) => {
    const edit = replacementEdits.get(issue.id);
    if (!edit) return { ...issue };
    const { scope, trigger, limit, replacement } = edit;
    return {
      ...issue, conditions: scope.trim(),
      replacement_limit: { trigger: trigger.trim(), limit: limit.trim(), replacement: replacement.trim() },
    };
  });
  const replacementEditors = !session.document.personalSave && activeIssues.map((issue, index) => {
    const stored = issue.replacement_limit;
    if (issue.form !== "rule" || !issue.material_source_digest || (stored && !revising)) return null;
    const edit = replacementEdits.get(issue.id);
    const fieldId = `replacement-${session.id}-${index}`;
    return (
      <details className="kdna-studio-save-options" key={issue.id} open={edit ? true : undefined}>
        <summary>{t(stored ? "kdnaStudio.replacementSavedTitle" : "kdnaStudio.replacementTitle")} · {issue.question}</summary>
        <p className="kdna-studio-save-boundary">{t("kdnaStudio.replacementIntro")}</p>
        {edit ? (
          <>
            {replacementFields.map(([field, label]) => (
              <div key={field}>
                <label htmlFor={`${fieldId}-${field}`}>{t(label)}</label>
                <textarea
                  id={`${fieldId}-${field}`}
                  rows={2}
                  value={edit[field]}
                  onChange={(event) => setReplacementEdit(issue.id, { ...edit, [field]: event.target.value })}
                  disabled={saving}
                />
              </div>
            ))}
            <button type="button" className="kdna-studio-text-button" disabled={saving}
              onClick={() => setReplacementEdit(issue.id, undefined)}>
              {t("kdnaStudio.replacementDiscard")}
            </button>
          </>
        ) : (
          <button type="button" className="kdna-studio-secondary" disabled={saving}
            onClick={() => setReplacementEdit(issue.id, { scope: issue.conditions, ...(stored ?? { trigger: "", limit: "", replacement: "" }) })}>
            {t(stored ? "kdnaStudio.replacementEdit" : "kdnaStudio.replacementAdd")}
          </button>
        )}
      </details>
    );
  });

  const formDocument = (): StudioDocument => {
    const domains = [
      ...new Set(saveDomain.split(/[,，、\n]+/).map((value) => value.trim()).filter(Boolean)),
    ];
    return {
      ...session.document,
      title: saveTitle.trim(),
      domain: domains[0] || t("kdnaSpace.domains.unclassified"),
      domains,
      version: saveVersion.trim(),
      stage: "saved",
      updated: t("kdnaStudio.savedWindow"),
      issues: formIssues(),
      changes: [saveNote.trim() || t("kdnaStudio.newVersion"), ...session.document.changes],
    };
  };

  const save = async () => {
    if (saving) return;
    if (session.document.realSave) {
      setSaveError(t("kdnaStudio.errorRevisionRequired"));
      return;
    }
    if (!saveTitle.trim() || !saveVersion.trim() || !session.document.issues.length ||
      session.document.issues.some((item) => !item.question.trim() || !item.judgment.trim())) {
      if (!saveVersion.trim()) setSaveOptionsOpen(true);
      setSaveError(t("kdnaStudio.validation"));
      return;
    }
    if (hasMaterials) {
      setSaveError(t("kdnaStudio.materialsUnsupported", { count: session.materials.length }));
      return;
    }
    if (requiresReplacementFields) {
      setSaveError(t("kdnaStudio.replacementIncomplete"));
      return;
    }
    const doc = formDocument();
    setSaving(true);
    setSaveError("");
    try {
      const result = await onSave(doc);
      if (!result.ok || !result.entry) {
        setSaveError(errorFor(result));
        return;
      }
      const receipt = receiptFromResult(result, doc.title);
      if (!receipt) {
        setSaveError(t("kdnaStudio.errorEntryMissing"));
        return;
      }
      setRealSaved({ receipt, entry: result.entry });
    } catch {
      setSaveError(t("kdnaStudio.errorGeneric"));
    } finally {
      setSaving(false);
    }
  };

  const openRevision = () => {
    const current = savedView;
    if (!current) return;
    setRevisionTitle(session.document.title || current.receipt.title);
    setRevisionVersion(nextRevisionVersion(current.receipt.version));
    setRevisionNote("");
    setRevisionError("");
    setReplacementEdits(new Map());
    resetWithdrawal();
    setRevising(true);
  };

  function resetWithdrawal() {
    withdrawalRequest.current += 1;
    setWithdrawalCatalog({ status: "closed" });
    setWithdrawals([]);
    setWithdrawalConfirmed(false);
  }

  const loadWithdrawalCatalog = async () => {
    if (!savedView) return;
    const request = ++withdrawalRequest.current;
    const { asset_id, version } = savedView.receipt;
    setWithdrawalCatalog({ status: "loading" });
    try {
      const read = await libraryNativeRead({ asset_id, version, mode: "catalog" });
      if (request !== withdrawalRequest.current) return;
      if (read.ok && read.catalog?.length) setWithdrawalCatalog({ status: "ready", rows: read.catalog });
      else setWithdrawalCatalog({ status: "error" });
    } catch {
      if (request === withdrawalRequest.current) setWithdrawalCatalog({ status: "error" });
    }
  };

  const updateWithdrawal = (id: string, checked: boolean) => {
    setWithdrawals((current) => checked ? [...current, id] : current.filter((item) => item !== id));
    setWithdrawalConfirmed(false);
    setRevisionError("");
  };

  const revise = async () => {
    const current = savedView;
    if (!current || saving) return;
    if (!revisionTitle.trim() || !revisionVersion.trim() ||
      (!activeIssues.length && !withdrawals.length) ||
      activeIssues.some((item) => !item.question.trim() || !item.judgment.trim())) {
      setRevisionError(t("kdnaStudio.validation"));
      return;
    }
    if (!isNewerVersion(revisionVersion.trim(), current.receipt.version)) {
      setRevisionError(t("kdnaStudio.errorRevisionVersionNotNew"));
      return;
    }
    if (hasMaterials) {
      setRevisionError(t("kdnaStudio.materialsUnsupported", { count: session.materials.length }));
      return;
    }
    if (withdrawals.length && !withdrawalConfirmed) {
      setRevisionError(t("kdnaStudio.withdrawalConfirmationRequired"));
      return;
    }
    if (requiresReplacementFields) {
      setRevisionError(t("kdnaStudio.replacementIncomplete"));
      return;
    }
    const limitEdits = activeIssues.filter((issue) => {
      const edit = replacementEdits.get(issue.id);
      const stored = issue.replacement_limit;
      return edit && stored && (["trigger", "limit", "replacement"] as const).some((key) => edit[key].trim() !== stored[key]);
    }).map((issue) => issue.id);
    const doc: StudioRevisionDocument = {
      ...session.document,
      title: revisionTitle.trim(),
      version: revisionVersion.trim(),
      stage: "saved",
      updated: t("kdnaStudio.savedWindow"),
      issues: formIssues(),
      changes: [revisionNote.trim() || t("kdnaStudio.reviseChange"), ...session.document.changes],
      ...(withdrawals.length ? { withdrawn_judgment_ids: withdrawals } : {}),
      ...(limitEdits.length ? { replacement_limit_edits: limitEdits } : {}),
    };
    setSaving(true);
    setRevisionError("");
    setRevisionNotes([]);
    try {
      const result = await onRevise(doc, revisionNote.trim());
      if (!result.ok || !result.entry) {
        setRevisionError(errorFor(result));
        setRevisionNotes(result.mappingNotes || []);
        return;
      }
      const receipt = receiptFromResult(result, doc.title);
      if (!receipt) {
        setRevisionError(t("kdnaStudio.errorEntryMissing"));
        return;
      }
      setRealSaved({ receipt, entry: result.entry, notes: result.mappingNotes });
      setRevising(false);
      setRevisionNote("");
      setRevisionNotes([]);
    } catch {
      setRevisionError(t("kdnaStudio.errorGeneric"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="kdna-studio-side-panel" data-testid="kdna-save-panel">
      <div className="kdna-studio-panel-heading">
        <h2>{t(revising ? "kdnaStudio.reviseTitle" : savedView ? "kdnaStudio.realSavedTitle" : "kdnaStudio.saveTitle")}</h2>
        <button type="button" onClick={onClose} aria-label={t("kdnaStudio.close")} disabled={saving}>
          <Icon name="x" size={17} />
        </button>
      </div>
      {savedView ? (
        revising ? (
          <>
            <p>{t("kdnaStudio.reviseIntro")}</p>
            <p className="kdna-studio-save-boundary" data-testid="kdna-revise-base-version">
              {t("kdnaStudio.reviseBaseVersion")}: <code>{savedView.receipt.version}</code>
            </p>
            <form className="kdna-studio-save-form" onSubmit={(event) => { event.preventDefault(); void revise(); }}>
              <label htmlFor={`revise-title-${session.id}`}>{t("kdnaStudio.titleLabel")}</label>
              <input id={`revise-title-${session.id}`} value={revisionTitle}
                onChange={(event) => { setRevisionTitle(event.target.value); setRevisionError(""); }} />
              <label htmlFor={`revise-version-${session.id}`}>{t("kdnaStudio.reviseVersionLabel")}</label>
              <input id={`revise-version-${session.id}`} value={revisionVersion}
                onChange={(event) => { setRevisionVersion(event.target.value); setRevisionError(""); }} />
              <label htmlFor={`revise-note-${session.id}`}>{t("kdnaStudio.reviseNoteLabel")}</label>
              <textarea id={`revise-note-${session.id}`} value={revisionNote}
                onChange={(event) => setRevisionNote(event.target.value)}
                aria-describedby={`revise-withdrawal-${session.id}`}
                placeholder={t("kdnaStudio.reviseNotePlaceholder")} />
              <p className="kdna-studio-save-boundary" id={`revise-withdrawal-${session.id}`} data-testid="kdna-revise-withdrawal-boundary">
                {t("kdnaStudio.reviseWithdrawalBoundary")}
              </p>
              <p className="kdna-studio-save-boundary">{t("kdnaStudio.reviseBoundary")}</p>
              {!session.document.personalSave && (
                <div className="kdna-studio-withdrawal">
                  {withdrawalCatalog.status === "closed" && (
                    <button type="button" className="kdna-studio-secondary" onClick={() => void loadWithdrawalCatalog()} disabled={saving}>
                      {t("kdnaStudio.withdrawalOpen")}
                    </button>
                  )}
                  {withdrawalCatalog.status === "loading" && <p role="status">{t("kdnaStudio.withdrawalLoading")}</p>}
                  {withdrawalCatalog.status === "error" && (
                    <>
                      <p role="alert" className="kdna-studio-form-error">{t("kdnaStudio.withdrawalReadError")}</p>
                      <button type="button" className="kdna-studio-secondary" onClick={() => void loadWithdrawalCatalog()} disabled={saving}>
                        {t("kdnaStudio.withdrawalRetry")}
                      </button>
                    </>
                  )}
                  {withdrawalCatalog.status === "ready" && (
                    <fieldset disabled={saving}>
                      <legend>{t("kdnaStudio.withdrawalOpen")}</legend>
                      <p>{t("kdnaStudio.withdrawalHelp", { version: savedView.receipt.version })}</p>
                      {withdrawalCatalog.rows.map(({ judgment_id: id, focus }) => (
                        <label className="kdna-studio-withdrawal-option" key={id}>
                          <input type="checkbox" checked={withdrawals.includes(id)} onChange={(event) => updateWithdrawal(id, event.target.checked)} />
                          <span>{focus || id}{focus && <code>{id}</code>}</span>
                        </label>
                      ))}
                      {withdrawals.length > 0 && (
                        <label className="kdna-studio-withdrawal-option">
                          <input type="checkbox" checked={withdrawalConfirmed} onChange={(event) => {
                            setWithdrawalConfirmed(event.target.checked);
                            setRevisionError("");
                          }} />
                          <span>{t("kdnaStudio.withdrawalConfirm", { count: withdrawals.length })}</span>
                        </label>
                      )}
                    </fieldset>
                  )}
                </div>
              )}
              {replacementEditors}
              {hasMaterials && (
                <p role="alert" className="kdna-studio-form-error" data-testid="kdna-revise-material-warning">
                  {t("kdnaStudio.materialsUnsupported", { count: session.materials.length })}
                </p>
              )}
              {revisionError && <p role="alert" className="kdna-studio-form-error" data-testid="kdna-revise-error">{revisionError}</p>}
              {revisionNotes.length > 0 && (
                <details className="kdna-studio-save-notes" data-testid="kdna-revise-error-notes">
                  <summary>{t("kdnaStudio.reviseErrorNotesTitle")}</summary>
                  <ul>{revisionNotes.map((note) => <li key={note}><code>{note}</code></li>)}</ul>
                </details>
              )}
              {saving && <p className="kdna-studio-inline-status" role="status" data-testid="kdna-revise-saving">{t("kdnaStudio.reviseSaving")}</p>}
              <button type="submit" className="kdna-studio-primary" data-testid="kdna-revise-confirm" disabled={saving || hasMaterials}>
                {saving ? t("kdnaStudio.reviseSaving") : t("kdnaStudio.reviseConfirm")}<Icon name="chevronRight" size={15} />
              </button>
              <button type="button" className="kdna-studio-text-button" onClick={() => { setRevising(false); setRevisionError(""); }} disabled={saving}>
                {t("kdnaStudio.cancel")}
              </button>
            </form>
          </>
        ) : (
        <>
          <LineIllustration name="judgment-library" className="kdna-studio-save-illustration" />
          <p>{t("kdnaStudio.realSavedHint")}</p>
          <div className="kdna-studio-saved-work">
            <Icon name="book" size={23} />
            <strong>{savedView.receipt.title}</strong>
            <span>{savedView.receipt.version}</span>
          </div>
          <dl className="kdna-save-receipt" data-testid="kdna-real-save-receipt">
            <div>
              <dt>{t("kdnaStudio.realAssetId")}</dt>
              <dd><code data-testid="kdna-real-save-asset-id">{savedView.receipt.asset_id}</code></dd>
            </div>
            <div>
              <dt>{t("kdnaStudio.realVersion")}</dt>
              <dd><code data-testid="kdna-real-save-version">{savedView.receipt.version}</code></dd>
            </div>
            <div>
              <dt>{t("kdnaStudio.realFile")}</dt>
              <dd><code data-testid="kdna-real-save-file">{savedView.receipt.file || "—"}</code></dd>
            </div>
            <div>
              <dt>{t("kdnaStudio.realSha")}</dt>
              <dd><code data-testid="kdna-real-save-sha">{savedView.receipt.sha256 || "—"}</code></dd>
            </div>
            {savedView.receipt.library_root && (
              <div>
                <dt>{t("kdnaStudio.realLibraryRoot")}</dt>
                <dd><code>{savedView.receipt.library_root}</code></dd>
              </div>
            )}
          </dl>
          <p className="kdna-studio-save-boundary" data-testid="kdna-real-save-revision-note">
            {t("kdnaStudio.realSavedRevisionNote")}
          </p>
          {savedView.receipt.revision_from && (
            <p className="kdna-studio-save-boundary" data-testid="kdna-revise-old-version">
              {t("kdnaStudio.reviseOldVersionHint", { version: savedView.receipt.revision_from })}
            </p>
          )}
          {realSaved?.notes && realSaved.notes.length > 0 && (
            <details className="kdna-studio-save-notes" data-testid="kdna-revise-notes">
              <summary>{t("kdnaStudio.reviseNotesTitle")}</summary>
              <ul>{realSaved.notes.map((note) => <li key={note}><code>{note}</code></li>)}</ul>
            </details>
          )}
          <button type="button" className="kdna-studio-secondary" onClick={openRevision} data-testid="kdna-revise-open">
            {t("kdnaStudio.reviseOpen")}<Icon name="chevronRight" size={15} />
          </button>
          <button type="button" className="kdna-studio-primary" onClick={() => onReadReal(savedView.entry)} data-testid="kdna-read-saved">
            {t("kdnaStudio.readSaved")}<Icon name="chevronRight" size={15} />
          </button>
          <button type="button" className="kdna-studio-text-button" onClick={onClose}>
            {t("kdnaStudio.keepCreating")}
          </button>
        </>
        )
      ) : (
        <>
          <p>{t("kdnaStudio.saveIntro")}</p>
          <form className="kdna-studio-save-form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
            <label htmlFor={`title-${session.id}`}>{t("kdnaStudio.titleLabel")}</label>
            <input id={`title-${session.id}`} value={saveTitle} onChange={(event) => { setSaveTitle(event.target.value); setSaveError(""); }} />
            <label htmlFor={`note-${session.id}`}>{t("kdnaStudio.versionNote")}</label>
            <textarea id={`note-${session.id}`} value={saveNote} onChange={(event) => setSaveNote(event.target.value)} placeholder={t("kdnaStudio.versionPlaceholder")} />
            <details className="kdna-studio-save-options" open={saveOptionsOpen} onToggle={(event) => setSaveOptionsOpen(event.currentTarget.open)}>
              <summary>{t("kdnaStudio.saveOptions")} · {saveVersion}</summary>
              <label htmlFor={`domain-${session.id}`}>{t("kdnaStudio.domainLabel")}</label>
              <input id={`domain-${session.id}`} value={saveDomain} onChange={(event) => setSaveDomain(event.target.value)} placeholder={t("kdnaStudio.domainPlaceholder")} />
              <p className="kdna-studio-save-boundary">{t("kdnaStudio.domainHint")}</p>
              <label htmlFor={`version-${session.id}`}>{t("kdnaStudio.versionLabel")}</label>
              <input id={`version-${session.id}`} value={saveVersion} onChange={(event) => { setSaveVersion(event.target.value); setSaveError(""); }} />
            </details>
            {replacementEditors}
            <p className="kdna-studio-save-boundary">{t("kdnaStudio.saveBoundary")}</p>
            {hasMaterials && (
              <p role="alert" className="kdna-studio-form-error" data-testid="kdna-save-material-warning">
                {t("kdnaStudio.materialsUnsupported", { count: session.materials.length })}
              </p>
            )}
            {saveError && <p role="alert" className="kdna-studio-form-error" data-testid="kdna-save-error">{saveError}</p>}
            {saving && <p className="kdna-studio-inline-status" role="status" data-testid="kdna-save-saving">{t("kdnaStudio.realSaving")}</p>}
            <button type="submit" className="kdna-studio-primary" data-testid="kdna-save-confirm" disabled={saving || hasMaterials}>
              {saving ? t("kdnaStudio.realSaving") : t("kdnaStudio.saveConfirm")}<Icon name="chevronRight" size={15} />
            </button>
            {onSavePersonal && (
              <>
                <button
                  type="button"
                  className="kdna-studio-secondary"
                  data-testid="kdna-save-personal"
                  disabled={saving || hasMaterials || !saveVersion.trim()}
                  onClick={() => onSavePersonal(formDocument())}
                >
                  <Icon name="shield" size={15} />
                  {session.document.personalSave ? t("kdnaPersonal.reviseAction") : t("kdnaStudio.personalSaveAction")}
                </button>
                <p className="kdna-studio-save-boundary">{t("kdnaStudio.personalSaveActionHint")}</p>
              </>
            )}
            <button type="button" className="kdna-studio-text-button" onClick={onClose} disabled={saving}>{t("kdnaStudio.cancel")}</button>
          </form>
        </>
      )}
    </section>
  );
}
