import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { libraryNativeRead, type LibraryAssetEntry, type RealSaveResult } from "../api";
import type { PublishStudioRequest } from "../api/creationStudio";
import type {
  RealSaveReceipt,
  StudioDiffSummary,
  StudioDocument,
  StudioDraftSession,
  StudioPublishResult,
  StudioReplacementLimit,
  StudioRevisionDocument,
  StudioSession,
} from "./KdnaStudioTypes";
import { Icon } from "./Icon";
import { LineIllustration } from "./LineIllustration";
import { entryFromReceipt, isNewerVersion, nextRevisionVersion, receiptFromResult } from "./KdnaRealSave";
import { studioDraftToLegacyDocument } from "./KdnaStudioModel";

type SavedView = {
  receipt: RealSaveReceipt;
  entry: LibraryAssetEntry;
  notes?: string[];
  diffSummary?: StudioDiffSummary | null;
};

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

function initialVersion(versions: StudioDocument[], preferred?: string): string {
  if (preferred && /^\d+\.\d+(?:\.\d+)?$/.test(preferred.trim())) return preferred.trim();
  const latest = versions.find((doc) => doc.stage === "saved" && !doc.realSave);
  const major = latest ? Number.parseInt(latest.version, 10) || 1 : 1;
  let minor = latest ? (Number.parseInt(latest.version.split(".")[1], 10) || 0) + 1 : 0;
  const occupied = new Set(versions.filter((doc) => !doc.realSave).map((doc) => doc.version));
  while (occupied.has(`${major}.${minor}`)) minor += 1;
  return `${major}.${minor}`;
}

function receiptFromStudioDraft(draft: StudioDraftSession): RealSaveReceipt | null {
  if (!draft.published_asset) return null;
  return {
    asset_id: draft.published_asset.asset_id,
    version: draft.published_asset.version,
    title: draft.title,
    file: draft.published_asset.file || "",
    sha256: draft.published_asset.sha256 || "",
    library_root: draft.published_asset.library_root,
    protected: draft.published_asset.protected,
    recovery_code: draft.published_asset.recovery_code,
    ...(draft.source_asset?.mode === "revise" ? { revision_from: draft.source_asset.version } : {}),
    saved_at: draft.published_asset.published_at || draft.updated_at,
  };
}

function DiffSummaryCard({ diffSummary }: { diffSummary: StudioDiffSummary }) {
  const { t } = useTranslation();
  const affected = diffSummary.affected_by_change || [];
  return (
    <section className="kdna-save-diff-card" data-testid="kdna-save-diff-summary">
      <div className="kdna-save-diff-heading">
        <strong>{t("kdnaStudio.diffPreviewTitle")}</strong>
        {diffSummary.base_version && diffSummary.target_version && (
          <span className="kdna-save-diff-versions">
            {diffSummary.base_version} → {diffSummary.target_version}
          </span>
        )}
      </div>
      <div className="kdna-save-diff-badges">
        <span className="kdna-diff-pill is-added">
          {t("kdnaStudio.diffAdded", { count: diffSummary.added.length })}
        </span>
        <span className="kdna-diff-pill is-modified">
          {t("kdnaStudio.diffModified", { count: diffSummary.modified.length })}
        </span>
        {diffSummary.withdrawn.length > 0 && (
          <span className="kdna-diff-pill is-withdrawn">
            {t("kdnaStudio.diffWithdrawn", { count: diffSummary.withdrawn.length })}
          </span>
        )}
        <span className="kdna-diff-pill is-unchanged">
          {t("kdnaStudio.diffUnchanged", { count: diffSummary.unchanged_count })}
        </span>
      </div>
      {diffSummary.summary_lines.length > 0 && (
        <ul className="kdna-save-diff-lines">
          {diffSummary.summary_lines.map((line, index) => (
            <li key={index}>{line}</li>
          ))}
        </ul>
      )}
      {affected.length > 0 && (
        <div className="kdna-save-diff-affected" data-testid="kdna-save-diff-affected">
          <strong>{t("kdnaStudio.diffAffectedTitle", { count: affected.length })}</strong>
          <ul>
            {affected.map((item, idx) => (
              <li key={`${item.id}-${idx}`}>
                <code>{item.id}</code>
                {item.relationship && <span className="kdna-stage-pill">{item.relationship}</span>}
                {item.reason && <span>{item.reason}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {diffSummary.added.length > 0 && (
        <ul className="kdna-save-diff-changes" data-testid="kdna-save-diff-added-list">
          {diffSummary.added.map((item) => (
            <li key={`add-${item.id}`} className="kdna-diff-change-item is-added">
              <strong>+ {item.focus || item.id}</strong>
              {item.statement && <span>{item.statement}</span>}
            </li>
          ))}
        </ul>
      )}
      {diffSummary.modified.length > 0 && (
        <ul className="kdna-save-diff-changes" data-testid="kdna-save-diff-modified-list">
          {diffSummary.modified.map((item) => (
            <li key={item.id} className="kdna-diff-change-item is-modified" data-testid={`kdna-diff-mod-${item.id}`}>
              <strong>~ {item.focus || item.id}</strong>
              {item.field_diffs && item.field_diffs.length > 0 ? (
                <div className="kdna-diff-field-grid">
                  {item.field_diffs.map((fd, fdIdx) => (
                    <div key={`${item.id}-${fd.field}-${fdIdx}`} className="kdna-diff-field-row">
                      <span className="kdna-diff-field-name">{fd.field}</span>
                      <div className="kdna-diff-pair">
                        <span className="kdna-diff-before" data-testid={`kdna-diff-before-${item.id}`}>
                          {fd.before || t("kdnaStudio.diffEmptyValue")}
                        </span>
                        <span className="kdna-diff-after" data-testid={`kdna-diff-after-${item.id}`}>
                          {fd.after || t("kdnaStudio.diffEmptyValue")}
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              ) : (item.before || item.after) ? (
                <div className="kdna-diff-pair">
                  {item.before && (
                    <span className="kdna-diff-before" data-testid={`kdna-diff-before-${item.id}`}>
                      {item.before}
                    </span>
                  )}
                  {item.after && (
                    <span className="kdna-diff-after" data-testid={`kdna-diff-after-${item.id}`}>
                      {item.after}
                    </span>
                  )}
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
      {diffSummary.withdrawn.length > 0 && (
        <ul className="kdna-save-diff-changes" data-testid="kdna-save-diff-withdrawn-list">
          {diffSummary.withdrawn.map((item) => (
            <li key={`wd-${item.id}`} className="kdna-diff-change-item is-withdrawn">
              <strong>- {item.focus || item.id}</strong>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/**
 * Authoritative save / publish & revision drawer.
 * - Materials are provenance inputs and never block publishing or revising.
 * - Sticky primary CTA footer stays reachable even on 40+ judgment assets.
 * - Supports optional RFC-0018 AEAD password protection and human-readable revision diff preview.
 * - Folds raw SHA-256 / file / library_root into a collapsed "技术回执" disclosure.
 */
export function KdnaRealSavePanel({
  session,
  studioDraft,
  diffSummary = null,
  versions = [],
  onSave,
  onRevise,
  onPublishStudio,
  onSavePersonal,
  onReadReal,
  onClose,
  visible = true,
  onRefreshDiff,
}: {
  session?: StudioSession;
  studioDraft?: StudioDraftSession;
  diffSummary?: StudioDiffSummary | null;
  versions?: StudioDocument[];
  onSave?: (doc: StudioDocument) => Promise<RealSaveResult>;
  onRevise?: (doc: StudioRevisionDocument, note: string) => Promise<RealSaveResult>;
  onPublishStudio?: (payload: PublishStudioRequest) => Promise<StudioPublishResult>;
  onSavePersonal?: (doc: StudioDocument) => void;
  onReadReal: (entry: LibraryAssetEntry) => void;
  onClose: () => void;
  visible?: boolean;
  onRefreshDiff?: () => void;
}) {
  const { t } = useTranslation();
  const isStudioMode = Boolean(studioDraft && onPublishStudio);
  const derivedDoc = studioDraft ? studioDraftToLegacyDocument(studioDraft) : session!.document;
  const sessionKey = studioDraft?.draft_id || session?.id || "draft";
  const existing = studioDraft ? receiptFromStudioDraft(studioDraft) : session?.document.realSave;
  const isStudioRevision = Boolean(
    studioDraft?.source_asset?.mode === "revise" && studioDraft.source_asset.asset_id,
  );

  const [realSaved, setRealSaved] = useState<SavedView | null>(
    existing
      ? {
          receipt: existing,
          entry: entryFromReceipt(existing, derivedDoc),
          notes: existing.mapping_notes,
          diffSummary: existing.diff_summary ?? diffSummary,
        }
      : null,
  );
  const [saveTitle, setSaveTitle] = useState(derivedDoc.title);
  const [saveDomain, setSaveDomain] = useState(
    derivedDoc.domains?.join("、") || derivedDoc.domain,
  );
  const [saveVersion, setSaveVersion] = useState(() =>
    initialVersion(
      versions,
      isStudioRevision
        ? studioDraft?.source_asset?.next_version ||
            nextRevisionVersion(studioDraft?.source_asset?.version || "1.0.0")
        : studioDraft
          ? "1.0.0"
          : undefined,
    ),
  );
  const [saveNote, setSaveNote] = useState("");
  const [saveError, setSaveError] = useState("");
  const [saveOptionsOpen, setSaveOptionsOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [revising, setRevising] = useState(false);
  const [revisionTitle, setRevisionTitle] = useState(derivedDoc.title);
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

  // Optional RFC-0018 AEAD password protection + diff confirmation (Studio publish path)
  const [protectEnabled, setProtectEnabled] = useState(false);
  const [protectPassword, setProtectPassword] = useState("");
  const [protectConfirm, setProtectConfirm] = useState("");
  const [diffConfirmed, setDiffConfirmed] = useState(!isStudioRevision);
  const [activeDiff, setActiveDiff] = useState<StudioDiffSummary | null>(diffSummary);

  const withdrawalRequest = useRef(0);

  useEffect(() => {
    setActiveDiff(diffSummary);
    if (isStudioRevision) setDiffConfirmed(false);
  }, [diffSummary, isStudioRevision]);

  useEffect(() => {
    if (!visible) {
      setProtectPassword("");
      setProtectConfirm("");
      setRealSaved((current) => current?.receipt.recovery_code
        ? { ...current, receipt: { ...current.receipt, recovery_code: undefined } }
        : current);
    }
  }, [visible]);

  const savedView: SavedView | null =
    realSaved ??
    (existing
      ? {
          receipt: existing,
          entry: entryFromReceipt(existing, derivedDoc),
          notes: existing.mapping_notes,
          diffSummary: existing.diff_summary ?? activeDiff,
        }
      : null);

  function resetWithdrawal() {
    withdrawalRequest.current += 1;
    setWithdrawalCatalog({ status: "closed" });
    setWithdrawals([]);
    setWithdrawalConfirmed(false);
  }

  useEffect(() => {
    setSaveTitle(derivedDoc.title);
    setSaveDomain(derivedDoc.domains?.join("、") || derivedDoc.domain);
    setSaveVersion(
      initialVersion(
        versions,
        isStudioRevision
          ? studioDraft?.source_asset?.next_version ||
              nextRevisionVersion(studioDraft?.source_asset?.version || "1.0.0")
          : studioDraft
            ? "1.0.0"
            : undefined,
      ),
    );
    setSaveNote("");
    setSaveError("");
    setSaveOptionsOpen(false);
    setSaving(false);
    setRevising(false);
    setRevisionTitle(derivedDoc.title);
    setRevisionVersion(nextRevisionVersion(existing?.version || "1.0.0"));
    setRevisionNote("");
    setRevisionError("");
    setRevisionNotes([]);
    setReplacementEdits(new Map());
    setProtectEnabled(false);
    setProtectPassword("");
    setProtectConfirm("");
    setDiffConfirmed(!isStudioRevision);
    resetWithdrawal();
    setRealSaved(
      existing
        ? {
            receipt: existing,
            entry: entryFromReceipt(existing, derivedDoc),
            notes: existing.mapping_notes,
            diffSummary: existing.diff_summary ?? diffSummary,
          }
        : null,
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionKey]);

  const errorFor = (result: { code?: string; error?: string; entry?: LibraryAssetEntry }): string => {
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
        const coordinate = result.entry ? ` ${result.entry.asset_id} · ${result.entry.version}` : "";
        return `${t("kdnaStudio.errorPartialInstall")}${coordinate}`;
      }
      default:
        return result.error || (result.code ? `${t("kdnaStudio.errorGeneric")} (${result.code})` : t("kdnaStudio.errorGeneric"));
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

  const activeIssues = revising
    ? derivedDoc.issues.filter((issue) => !withdrawals.includes(issue.id))
    : derivedDoc.issues;

  const requiresReplacementFields = activeIssues.some((issue) => {
    const edit = replacementEdits.get(issue.id);
    return edit && replacementFields.some(([field]) => !edit[field].trim());
  });

  const formIssues = () =>
    activeIssues.map((issue) => {
      const edit = replacementEdits.get(issue.id);
      if (!edit) return { ...issue };
      const { scope, trigger, limit, replacement } = edit;
      return {
        ...issue,
        conditions: scope.trim(),
        replacement_limit: {
          trigger: trigger.trim(),
          limit: limit.trim(),
          replacement: replacement.trim(),
        },
      };
    });

  const replacementEditors =
    !derivedDoc.personalSave &&
    activeIssues.map((issue, index) => {
      const stored = issue.replacement_limit;
      if (issue.form !== "rule") return null;
      if (!isStudioMode && (!issue.material_source_digest || (stored && !revising))) return null;
      if (isStudioMode && stored && !revising && !isStudioRevision) return null;
      const edit = replacementEdits.get(issue.id);
      const fieldId = `replacement-${sessionKey}-${index}`;
      return (
        <details className="kdna-studio-save-options" key={issue.id} open={edit ? true : undefined}>
          <summary>
            {t(stored ? "kdnaStudio.replacementSavedTitle" : "kdnaStudio.replacementTitle")} · {issue.question}
          </summary>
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
              <button
                type="button"
                className="kdna-studio-text-button"
                disabled={saving}
                onClick={() => setReplacementEdit(issue.id, undefined)}
              >
                {t("kdnaStudio.replacementDiscard")}
              </button>
            </>
          ) : (
            <button
              type="button"
              className="kdna-studio-secondary"
              disabled={saving}
              onClick={() =>
                setReplacementEdit(issue.id, {
                  scope: issue.conditions,
                  ...(stored ?? { trigger: "", limit: "", replacement: "" }),
                })
              }
            >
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
      ...derivedDoc,
      title: saveTitle.trim(),
      domain: domains[0] || t("kdnaSpace.domains.unclassified"),
      domains,
      version: saveVersion.trim(),
      stage: "saved",
      updated: t("kdnaStudio.savedWindow"),
      issues: formIssues(),
      changes: [saveNote.trim() || t("kdnaStudio.newVersion"), ...derivedDoc.changes],
    };
  };

  const studioReplacementPayload = () => {
    const out: Record<string, { scope: string; trigger: string; limit: string; replacement: string }> = {};
    for (const issue of activeIssues) {
      const edit = replacementEdits.get(issue.id);
      if (edit && replacementFields.every(([field]) => edit[field].trim())) {
        out[issue.id] = {
          scope: edit.scope.trim(),
          trigger: edit.trigger.trim(),
          limit: edit.limit.trim(),
          replacement: edit.replacement.trim(),
        };
      }
    }
    return Object.keys(out).length ? out : undefined;
  };

  const publishStudio = async () => {
    if (!studioDraft || !onPublishStudio || saving) return;
    const adoptedJudgments = studioDraft.judgments.filter(
      (j) => j.adoption !== "set_aside" && !withdrawals.includes(j.id),
    );
    if (!saveTitle.trim() || !saveVersion.trim() || adoptedJudgments.length === 0) {
      if (!saveVersion.trim()) setSaveOptionsOpen(true);
      setSaveError(t("kdnaStudio.validation"));
      return;
    }
    if (withdrawals.length && !withdrawalConfirmed) {
      setSaveError(t("kdnaStudio.withdrawalConfirmationRequired"));
      return;
    }
    if (requiresReplacementFields) {
      setSaveError(t("kdnaStudio.replacementIncomplete"));
      return;
    }
    if (isStudioRevision && (!activeDiff || !diffConfirmed)) {
      setSaveError(t("kdnaStudio.diffConfirmRequired"));
      return;
    }
    if (protectEnabled) {
      if (protectPassword.length < 8) {
        setSaveError(t("kdnaStudio.protectPasswordTooShort"));
        return;
      }
      if (protectPassword !== protectConfirm) {
        setSaveError(t("kdnaStudio.protectPasswordMismatch"));
        return;
      }
    }
    setSaving(true);
    setSaveError("");
    try {
      const replLimits = studioReplacementPayload();
      const result = await onPublishStudio({
        title: saveTitle.trim(),
        domain: saveDomain.trim() || undefined,
        version: saveVersion.trim(),
        note: saveNote.trim() || undefined,
        confirm_diff: isStudioRevision ? true : undefined,
        ...(withdrawals.length ? { withdrawn_judgment_ids: withdrawals } : {}),
        ...(replLimits ? { replacement_limits: replLimits } : {}),
        ...(protectEnabled ? { protect_password: protectPassword } : {}),
      });
      if (!result.ok) {
        if (result.diff_summary) setActiveDiff(result.diff_summary);
        setSaveError(errorFor(result));
        return;
      }
      const entry = result.entry || result.library_entry;
      const assetId = result.asset_id || entry?.asset_id;
      const version = result.version || entry?.version || saveVersion.trim();
      if (!assetId || !version) {
        setSaveError(t("kdnaStudio.errorEntryMissing"));
        return;
      }
      const receipt: RealSaveReceipt = {
        asset_id: assetId,
        version,
        title: saveTitle.trim(),
        file: result.file || entry?.file || "",
        sha256: result.sha256 || "",
        library_root: result.library_root,
        protected: result.protected,
        recovery_code: result.recovery_code,
        ...(isStudioRevision && studioDraft.source_asset?.version
          ? { revision_from: studioDraft.source_asset.version }
          : {}),
        diff_summary: result.diff_summary ?? activeDiff ?? undefined,
        saved_at: new Date().toISOString(),
      };
      setRealSaved({
        receipt,
        entry: entry || entryFromReceipt(receipt, formDocument()),
        diffSummary: result.diff_summary ?? activeDiff,
      });
      setProtectPassword("");
      setProtectConfirm("");
    } catch {
      setSaveError(t("kdnaStudio.errorGeneric"));
    } finally {
      setSaving(false);
    }
  };

  const save = async () => {
    if (isStudioMode) {
      await publishStudio();
      return;
    }
    if (saving || !onSave) return;
    if (derivedDoc.realSave) {
      setSaveError(t("kdnaStudio.errorRevisionRequired"));
      return;
    }
    if (
      !saveTitle.trim() ||
      !saveVersion.trim() ||
      !derivedDoc.issues.length ||
      derivedDoc.issues.some((item) => !item.question.trim() || !item.judgment.trim())
    ) {
      if (!saveVersion.trim()) setSaveOptionsOpen(true);
      setSaveError(t("kdnaStudio.validation"));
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
    setRevisionTitle(derivedDoc.title || current.receipt.title);
    setRevisionVersion(nextRevisionVersion(current.receipt.version));
    setRevisionNote("");
    setRevisionError("");
    setReplacementEdits(new Map());
    resetWithdrawal();
    setRevising(true);
  };

  const loadWithdrawalCatalog = async () => {
    const asset_id = savedView?.receipt.asset_id || studioDraft?.source_asset?.asset_id;
    const version = savedView?.receipt.version || studioDraft?.source_asset?.version;
    if (!asset_id || !version) return;
    const request = ++withdrawalRequest.current;
    setWithdrawalCatalog({ status: "loading" });
    try {
      const read = await libraryNativeRead({ asset_id, version, mode: "catalog" });
      if (request !== withdrawalRequest.current) return;
      if (read.ok && read.catalog?.length) {
        setWithdrawalCatalog({ status: "ready", rows: read.catalog });
        return;
      }
      if (isStudioMode && studioDraft?.judgments.length) {
        setWithdrawalCatalog({
          status: "ready",
          rows: studioDraft.judgments
            .filter((j) => j.adoption !== "set_aside")
            .map((j) => ({ judgment_id: j.id, focus: j.focus })),
        });
        return;
      }
      setWithdrawalCatalog({ status: "error" });
    } catch {
      if (request !== withdrawalRequest.current) return;
      if (isStudioMode && studioDraft?.judgments.length) {
        setWithdrawalCatalog({
          status: "ready",
          rows: studioDraft.judgments
            .filter((j) => j.adoption !== "set_aside")
            .map((j) => ({ judgment_id: j.id, focus: j.focus })),
        });
      } else {
        setWithdrawalCatalog({ status: "error" });
      }
    }
  };

  const updateWithdrawal = (id: string, checked: boolean) => {
    setWithdrawals((current) => (checked ? [...current, id] : current.filter((item) => item !== id)));
    setWithdrawalConfirmed(false);
    setRevisionError("");
  };

  const revise = async () => {
    const current = savedView;
    if (!current || saving) return;
    if (isStudioMode && onPublishStudio) {
      if (!revisionTitle.trim() || !revisionVersion.trim()) {
        setRevisionError(t("kdnaStudio.validation"));
        return;
      }
      if (!isNewerVersion(revisionVersion.trim(), current.receipt.version)) {
        setRevisionError(t("kdnaStudio.errorRevisionVersionNotNew"));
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
      setSaving(true);
      setRevisionError("");
      try {
        const replLimits = studioReplacementPayload();
        const result = await onPublishStudio({
          title: revisionTitle.trim(),
          version: revisionVersion.trim(),
          note: revisionNote.trim() || undefined,
          confirm_diff: true,
          ...(withdrawals.length ? { withdrawn_judgment_ids: withdrawals } : {}),
          ...(replLimits ? { replacement_limits: replLimits } : {}),
        });
        if (!result.ok) {
          setRevisionError(errorFor(result));
          return;
        }
        const entry = result.entry || result.library_entry;
        const receipt: RealSaveReceipt = {
          asset_id: result.asset_id || current.receipt.asset_id,
          version: result.version || revisionVersion.trim(),
          title: revisionTitle.trim(),
          file: result.file || entry?.file || "",
          sha256: result.sha256 || "",
          library_root: result.library_root,
          revision_from: current.receipt.version,
          diff_summary: result.diff_summary ?? undefined,
          saved_at: new Date().toISOString(),
        };
        setRealSaved({
          receipt,
          entry: entry || entryFromReceipt(receipt, derivedDoc),
          diffSummary: result.diff_summary,
        });
        setRevising(false);
        setRevisionNote("");
      } catch {
        setRevisionError(t("kdnaStudio.errorGeneric"));
      } finally {
        setSaving(false);
      }
      return;
    }

    if (!onRevise) return;
    if (
      !revisionTitle.trim() ||
      !revisionVersion.trim() ||
      (!activeIssues.length && !withdrawals.length) ||
      activeIssues.some((item) => !item.question.trim() || !item.judgment.trim())
    ) {
      setRevisionError(t("kdnaStudio.validation"));
      return;
    }
    if (!isNewerVersion(revisionVersion.trim(), current.receipt.version)) {
      setRevisionError(t("kdnaStudio.errorRevisionVersionNotNew"));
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
    const limitEdits = activeIssues
      .filter((issue) => {
        const edit = replacementEdits.get(issue.id);
        const stored = issue.replacement_limit;
        return (
          edit &&
          stored &&
          (["trigger", "limit", "replacement"] as const).some((key) => edit[key].trim() !== stored[key])
        );
      })
      .map((issue) => issue.id);

    const doc: StudioRevisionDocument = {
      ...derivedDoc,
      title: revisionTitle.trim(),
      version: revisionVersion.trim(),
      stage: "saved",
      updated: t("kdnaStudio.savedWindow"),
      issues: formIssues(),
      changes: [revisionNote.trim() || t("kdnaStudio.reviseChange"), ...derivedDoc.changes],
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

  const formId = `kdna-save-form-${sessionKey}`;
  const reviseFormId = `kdna-revise-form-${sessionKey}`;

  return (
    <section className="kdna-studio-side-panel kdna-save-panel-shell" hidden={!visible} data-testid="kdna-save-panel">
      <div className="kdna-studio-panel-heading">
        <h2>
          {t(
            revising
              ? "kdnaStudio.reviseTitle"
              : savedView
                ? "kdnaStudio.realSavedTitle"
                : isStudioRevision
                  ? "kdnaStudio.reviseTitle"
                  : "kdnaStudio.saveTitle",
          )}
        </h2>
        <button type="button" onClick={onClose} aria-label={t("kdnaStudio.close")} disabled={saving}>
          <Icon name="x" size={17} />
        </button>
      </div>

      {savedView ? (
        revising ? (
          <>
            <div className="kdna-save-panel-body">
              <p>{t("kdnaStudio.reviseIntro")}</p>
              <p className="kdna-studio-save-boundary" data-testid="kdna-revise-base-version">
                {t("kdnaStudio.reviseBaseVersion")}: <code>{savedView.receipt.version}</code>
              </p>
              <form
                id={reviseFormId}
                className="kdna-studio-save-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  void revise();
                }}
              >
                <label htmlFor={`revise-title-${sessionKey}`}>{t("kdnaStudio.titleLabel")}</label>
                <input
                  id={`revise-title-${sessionKey}`}
                  value={revisionTitle}
                  onChange={(event) => {
                    setRevisionTitle(event.target.value);
                    setRevisionError("");
                  }}
                />
                <label htmlFor={`revise-version-${sessionKey}`}>{t("kdnaStudio.reviseVersionLabel")}</label>
                <input
                  id={`revise-version-${sessionKey}`}
                  value={revisionVersion}
                  onChange={(event) => {
                    setRevisionVersion(event.target.value);
                    setRevisionError("");
                  }}
                />
                <label htmlFor={`revise-note-${sessionKey}`}>{t("kdnaStudio.reviseNoteLabel")}</label>
                <textarea
                  id={`revise-note-${sessionKey}`}
                  value={revisionNote}
                  onChange={(event) => setRevisionNote(event.target.value)}
                  aria-describedby={`revise-withdrawal-${sessionKey}`}
                  placeholder={t("kdnaStudio.reviseNotePlaceholder")}
                />
                <p
                  className="kdna-studio-save-boundary"
                  id={`revise-withdrawal-${sessionKey}`}
                  data-testid="kdna-revise-withdrawal-boundary"
                >
                  {t("kdnaStudio.reviseWithdrawalBoundary")}
                </p>
                <p className="kdna-studio-save-boundary">{t("kdnaStudio.reviseBoundary")}</p>
                {!derivedDoc.personalSave && (
                  <div className="kdna-studio-withdrawal" data-testid="kdna-studio-withdrawal">
                    {withdrawalCatalog.status === "closed" && (
                      <button
                        type="button"
                        className="kdna-studio-secondary"
                        onClick={() => void loadWithdrawalCatalog()}
                        disabled={saving}
                      >
                        {t("kdnaStudio.withdrawalOpen")}
                      </button>
                    )}
                    {withdrawalCatalog.status === "loading" && (
                      <p role="status">{t("kdnaStudio.withdrawalLoading")}</p>
                    )}
                    {withdrawalCatalog.status === "error" && (
                      <>
                        <p role="alert" className="kdna-studio-form-error">
                          {t("kdnaStudio.withdrawalReadError")}
                        </p>
                        <button
                          type="button"
                          className="kdna-studio-secondary"
                          onClick={() => void loadWithdrawalCatalog()}
                          disabled={saving}
                        >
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
                            <input
                              type="checkbox"
                              checked={withdrawals.includes(id)}
                              onChange={(event) => updateWithdrawal(id, event.target.checked)}
                            />
                            <span>
                              {focus || id}
                              {focus && <code>{id}</code>}
                            </span>
                          </label>
                        ))}
                        {withdrawals.length > 0 && (
                          <label className="kdna-studio-withdrawal-option">
                            <input
                              type="checkbox"
                              checked={withdrawalConfirmed}
                              onChange={(event) => {
                                setWithdrawalConfirmed(event.target.checked);
                                setRevisionError("");
                              }}
                            />
                            <span>{t("kdnaStudio.withdrawalConfirm", { count: withdrawals.length })}</span>
                          </label>
                        )}
                      </fieldset>
                    )}
                  </div>
                )}
                {replacementEditors}
                {revisionError && (
                  <p role="alert" className="kdna-studio-form-error" data-testid="kdna-revise-error">
                    {revisionError}
                  </p>
                )}
                {revisionNotes.length > 0 && (
                  <details className="kdna-studio-save-notes" data-testid="kdna-revise-error-notes">
                    <summary>{t("kdnaStudio.reviseErrorNotesTitle")}</summary>
                    <ul>
                      {revisionNotes.map((note) => (
                        <li key={note}>
                          <code>{note}</code>
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
                {saving && (
                  <p className="kdna-studio-inline-status" role="status" data-testid="kdna-revise-saving">
                    {t("kdnaStudio.reviseSaving")}
                  </p>
                )}
              </form>
            </div>
            <div className="kdna-save-sticky-footer">
              <button
                type="submit"
                form={reviseFormId}
                className="kdna-studio-primary"
                data-testid="kdna-revise-confirm"
                disabled={saving}
              >
                {saving ? t("kdnaStudio.reviseSaving") : t("kdnaStudio.reviseConfirm")}
                <Icon name="chevronRight" size={15} />
              </button>
              <button
                type="button"
                className="kdna-studio-text-button"
                onClick={() => {
                  setRevising(false);
                  setRevisionError("");
                }}
                disabled={saving}
              >
                {t("kdnaStudio.cancel")}
              </button>
            </div>
          </>
        ) : (
          <>
            <div className="kdna-save-panel-body">
              <LineIllustration name="judgment-library" className="kdna-studio-save-illustration" />
              <p>{t("kdnaStudio.realSavedHint")}</p>
              <div className="kdna-studio-saved-work">
                <Icon name="file" size={23} />
                <strong>{savedView.receipt.title}</strong>
                <span>{savedView.receipt.version}</span>
              </div>

              {savedView.diffSummary && <DiffSummaryCard diffSummary={savedView.diffSummary} />}

              {savedView.receipt.recovery_code && (
                <div className="kdna-save-recovery-box" data-testid="kdna-save-recovery-code">
                  <strong>{t("kdnaStudio.recoveryCodeNotice")}</strong>
                  <code>{savedView.receipt.recovery_code}</code>
                </div>
              )}

              <p className="kdna-studio-save-boundary" data-testid="kdna-real-save-revision-note">
                {t("kdnaStudio.realSavedRevisionNote")}
              </p>
              {savedView.receipt.revision_from && (
                <p className="kdna-studio-save-boundary" data-testid="kdna-revise-old-version">
                  {t("kdnaStudio.reviseOldVersionHint", { version: savedView.receipt.revision_from })}
                </p>
              )}
              {savedView.notes && savedView.notes.length > 0 && (
                <details className="kdna-studio-save-notes" data-testid="kdna-revise-notes">
                  <summary>{t("kdnaStudio.reviseNotesTitle")}</summary>
                  <ul>
                    {savedView.notes.map((note) => (
                      <li key={note}>
                        <code>{note}</code>
                      </li>
                    ))}
                  </ul>
                </details>
              )}

              {/* Fold raw SHA-256 / file / library_root into a clean collapsed technical receipt */}
              <details className="kdna-technical-receipt" data-testid="kdna-technical-receipt">
                <summary>{t("kdnaStudio.technicalReceiptToggle")}</summary>
                <dl className="kdna-save-receipt" data-testid="kdna-real-save-receipt">
                  <div>
                    <dt>{t("kdnaStudio.realAssetId")}</dt>
                    <dd>
                      <code data-testid="kdna-real-save-asset-id">{savedView.receipt.asset_id}</code>
                    </dd>
                  </div>
                  <div>
                    <dt>{t("kdnaStudio.realVersion")}</dt>
                    <dd>
                      <code data-testid="kdna-real-save-version">{savedView.receipt.version}</code>
                    </dd>
                  </div>
                  <div>
                    <dt>{t("kdnaStudio.realFile")}</dt>
                    <dd>
                      <code data-testid="kdna-real-save-file">{savedView.receipt.file || "—"}</code>
                    </dd>
                  </div>
                  <div>
                    <dt>{t("kdnaStudio.realSha")}</dt>
                    <dd>
                      <code data-testid="kdna-real-save-sha">{savedView.receipt.sha256 || "—"}</code>
                    </dd>
                  </div>
                  {savedView.receipt.library_root && (
                    <div>
                      <dt>{t("kdnaStudio.realLibraryRoot")}</dt>
                      <dd>
                        <code>{savedView.receipt.library_root}</code>
                      </dd>
                    </div>
                  )}
                </dl>
              </details>
            </div>

            <div className="kdna-save-sticky-footer">
              <button
                type="button"
                className="kdna-studio-primary"
                onClick={() => onReadReal(savedView.entry)}
                data-testid="kdna-read-saved"
              >
                {t("kdnaStudio.readSaved")}
                <Icon name="chevronRight" size={15} />
              </button>
              <button
                type="button"
                className="kdna-studio-secondary"
                onClick={openRevision}
                data-testid="kdna-revise-open"
              >
                {t("kdnaStudio.reviseOpen")}
                <Icon name="chevronRight" size={15} />
              </button>
              <button type="button" className="kdna-studio-text-button" onClick={onClose}>
                {t("kdnaStudio.keepCreating")}
              </button>
            </div>
          </>
        )
      ) : (
        <>
          <div className="kdna-save-panel-body">
            <p>{t(isStudioRevision ? "kdnaStudio.reviseIntro" : "kdnaStudio.saveIntro")}</p>
            {isStudioRevision && studioDraft?.source_asset && (
              <p className="kdna-studio-save-boundary" data-testid="kdna-revise-base-version">
                {t("kdnaStudio.reviseBaseVersion")}: <code>{studioDraft.source_asset.version}</code>
              </p>
            )}
            {activeDiff && <DiffSummaryCard diffSummary={activeDiff} />}
            {isStudioRevision && !activeDiff && onRefreshDiff && (
              <p className="kdna-studio-save-boundary" role="status">
                {t("kdnaStudio.diffConfirmRequired")}{" "}
                <button type="button" className="kdna-studio-secondary" onClick={onRefreshDiff}>{t("common.retry")}</button>
              </p>
            )}

            <form
              id={formId}
              className="kdna-studio-save-form"
              onSubmit={(event) => {
                event.preventDefault();
                void save();
              }}
            >
              <label htmlFor={`title-${sessionKey}`}>{t("kdnaStudio.titleLabel")}</label>
              <input
                id={`title-${sessionKey}`}
                value={saveTitle}
                onChange={(event) => {
                  setSaveTitle(event.target.value);
                  setSaveError("");
                }}
              />
              <label htmlFor={`note-${sessionKey}`}>{t("kdnaStudio.versionNote")}</label>
              <textarea
                id={`note-${sessionKey}`}
                value={saveNote}
                onChange={(event) => setSaveNote(event.target.value)}
                placeholder={t("kdnaStudio.versionPlaceholder")}
              />
              <details
                className="kdna-studio-save-options"
                open={saveOptionsOpen}
                onToggle={(event) => setSaveOptionsOpen(event.currentTarget.open)}
              >
                <summary>
                  {t("kdnaStudio.saveOptions")} · {saveVersion}
                </summary>
                <label htmlFor={`domain-${sessionKey}`}>{t("kdnaStudio.domainLabel")}</label>
                <input
                  id={`domain-${sessionKey}`}
                  value={saveDomain}
                  onChange={(event) => setSaveDomain(event.target.value)}
                  placeholder={t("kdnaStudio.domainPlaceholder")}
                />
                <p className="kdna-studio-save-boundary">{t("kdnaStudio.domainHint")}</p>
                <label htmlFor={`version-${sessionKey}`}>{t("kdnaStudio.versionLabel")}</label>
                <input
                  id={`version-${sessionKey}`}
                  value={saveVersion}
                  onChange={(event) => {
                    setSaveVersion(event.target.value);
                    setSaveError("");
                  }}
                />
              </details>

              {isStudioMode && (
                <div className="kdna-save-protect-box" data-testid="kdna-save-protect-section">
                  <label className="kdna-studio-withdrawal-option">
                    <input
                      type="checkbox"
                      checked={protectEnabled}
                      onChange={(event) => {
                        setProtectEnabled(event.target.checked);
                        setSaveError("");
                      }}
                      data-testid="kdna-save-protect-toggle"
                    />
                    <span>{t("kdnaStudio.protectToggle")}</span>
                  </label>
                  {protectEnabled && (
                    <div className="kdna-save-protect-fields">
                      <p className="kdna-studio-save-boundary">{t("kdnaStudio.protectPasswordHint")}</p>
                      <label htmlFor={`protect-pw-${sessionKey}`}>{t("kdnaStudio.protectPasswordLabel")}</label>
                      <input
                        id={`protect-pw-${sessionKey}`}
                        type="password"
                        value={protectPassword}
                        placeholder={t("kdnaStudio.protectPasswordPlaceholder")}
                        onChange={(event) => {
                          setProtectPassword(event.target.value);
                          setSaveError("");
                        }}
                        data-testid="kdna-save-protect-password"
                      />
                      <label htmlFor={`protect-pw2-${sessionKey}`}>
                        {t("kdnaStudio.protectPasswordConfirmLabel")}
                      </label>
                      <input
                        id={`protect-pw2-${sessionKey}`}
                        type="password"
                        value={protectConfirm}
                        placeholder={t("kdnaStudio.protectPasswordPlaceholder")}
                        onChange={(event) => {
                          setProtectConfirm(event.target.value);
                          setSaveError("");
                        }}
                        data-testid="kdna-save-protect-confirm"
                      />
                    </div>
                  )}
                </div>
              )}

              {isStudioRevision && !derivedDoc.personalSave && (
                <div className="kdna-studio-withdrawal" data-testid="kdna-studio-revision-withdrawal">
                  {withdrawalCatalog.status === "closed" && (
                    <button
                      type="button"
                      className="kdna-studio-secondary"
                      onClick={() => void loadWithdrawalCatalog()}
                      disabled={saving}
                      data-testid="kdna-withdrawal-open-btn"
                    >
                      {t("kdnaStudio.withdrawalOpen")}
                    </button>
                  )}
                  {withdrawalCatalog.status === "loading" && (
                    <p role="status">{t("kdnaStudio.withdrawalLoading")}</p>
                  )}
                  {withdrawalCatalog.status === "error" && (
                    <>
                      <p role="alert" className="kdna-studio-form-error">
                        {t("kdnaStudio.withdrawalReadError")}
                      </p>
                      <button
                        type="button"
                        className="kdna-studio-secondary"
                        onClick={() => void loadWithdrawalCatalog()}
                        disabled={saving}
                      >
                        {t("kdnaStudio.withdrawalRetry")}
                      </button>
                    </>
                  )}
                  {withdrawalCatalog.status === "ready" && (
                    <fieldset disabled={saving}>
                      <legend>{t("kdnaStudio.withdrawalOpen")}</legend>
                      <p>
                        {t("kdnaStudio.withdrawalHelp", {
                          version: studioDraft?.source_asset?.version || saveVersion,
                        })}
                      </p>
                      {withdrawalCatalog.rows.map(({ judgment_id: id, focus }) => (
                        <label className="kdna-studio-withdrawal-option" key={id}>
                          <input
                            type="checkbox"
                            checked={withdrawals.includes(id)}
                            onChange={(event) => updateWithdrawal(id, event.target.checked)}
                          />
                          <span>
                            {focus || id}
                            {focus && <code>{id}</code>}
                          </span>
                        </label>
                      ))}
                      {withdrawals.length > 0 && (
                        <label className="kdna-studio-withdrawal-option">
                          <input
                            type="checkbox"
                            checked={withdrawalConfirmed}
                            onChange={(event) => {
                              setWithdrawalConfirmed(event.target.checked);
                              setSaveError("");
                            }}
                          />
                          <span>{t("kdnaStudio.withdrawalConfirm", { count: withdrawals.length })}</span>
                        </label>
                      )}
                    </fieldset>
                  )}
                </div>
              )}

              {isStudioRevision && activeDiff && (
                <label className="kdna-studio-withdrawal-option" data-testid="kdna-save-diff-confirm-row">
                  <input
                    type="checkbox"
                    checked={diffConfirmed}
                    onChange={(event) => {
                      setDiffConfirmed(event.target.checked);
                      setSaveError("");
                    }}
                    data-testid="kdna-save-diff-confirm"
                  />
                  <span>{t("kdnaStudio.diffConfirmCheckbox")}</span>
                </label>
              )}

              {replacementEditors}
              <p className="kdna-studio-save-boundary">{t("kdnaStudio.saveBoundary")}</p>
              {saveError && (
                <p role="alert" className="kdna-studio-form-error" data-testid="kdna-save-error">
                  {saveError}
                </p>
              )}
              {saving && (
                <p className="kdna-studio-inline-status" role="status" data-testid="kdna-save-saving">
                  {t("kdnaStudio.realSaving")}
                </p>
              )}
            </form>
          </div>

          <div className="kdna-save-sticky-footer">
            {isStudioMode && protectEnabled && (
              <p
                className="kdna-offline-password-warning"
                role="note"
                data-testid="kdna-offline-password-warning"
              >
                <Icon name="shield" size={13} />
                <span>{t("kdnaStudio.offlinePasswordWarning")}</span>
              </p>
            )}
            <button
              type="submit"
              form={formId}
              className="kdna-studio-primary"
              data-testid="kdna-save-confirm"
              disabled={saving || (isStudioRevision && (!activeDiff || !diffConfirmed))}
            >
              {saving
                ? t("kdnaStudio.realSaving")
                : t(isStudioRevision ? "kdnaStudio.reviseConfirm" : "kdnaStudio.saveConfirm")}
              <Icon name="chevronRight" size={15} />
            </button>
            {onSavePersonal && !isStudioMode && (
              <>
                <button
                  type="button"
                  className="kdna-studio-secondary"
                  data-testid="kdna-save-personal"
                  disabled={saving || !saveVersion.trim()}
                  onClick={() => onSavePersonal(formDocument())}
                >
                  <Icon name="shield" size={15} />
                  {derivedDoc.personalSave
                    ? t("kdnaPersonal.reviseAction")
                    : t("kdnaStudio.personalSaveAction")}
                </button>
                <p className="kdna-studio-save-boundary">{t("kdnaStudio.personalSaveActionHint")}</p>
              </>
            )}
            <button type="button" className="kdna-studio-text-button" onClick={onClose} disabled={saving}>
              {t("kdnaStudio.cancel")}
            </button>
          </div>
        </>
      )}
    </section>
  );
}
