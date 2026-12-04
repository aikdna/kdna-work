import { useEffect, useId, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Icon } from "./Icon";
import {
  confirmJudgmentProposal,
  discardJudgmentProposal,
  proposeJudgmentFromFeedback,
  type ConfirmProposalResult,
  type FeedbackProposal,
} from "../api/kdnaFeedback";
import type { CreationStudioSeed } from "./KdnaStudioTypes";
import "./FeedbackToJudgmentSheet.css";

export type FeedbackTriageMode = "once_only" | "one_time_exception" | "lasting_judgment";

export type FeedbackToJudgmentSheetProps = {
  open: boolean;
  taskId: string;
  turnId: string;
  feedbackText: string;
  assetId?: string;
  assetVersion?: string;
  judgmentId?: string;
  initialProposal?: FeedbackProposal | null;
  onClose: () => void;
  onConfirmed?: (result: ConfirmProposalResult) => void;
  onOpenInStudio?: (seed: CreationStudioSeed) => void;
};

export const CORE_ANSWER_KIND_OPTIONS = [
  "guidance",
  "preference",
  "determination",
  "evaluation",
  "diagnosis",
  "stance",
  "classification",
  "selection",
  "ranking",
  "applicability",
  "adjustment",
  "interpretation",
  "estimate",
  "prediction",
  "status",
  "composite",
  "other",
] as const;

type CoreAnswerKind = (typeof CORE_ANSWER_KIND_OPTIONS)[number];

function isCoreAnswerKind(kind: string): kind is CoreAnswerKind {
  return (CORE_ANSWER_KIND_OPTIONS as readonly string[]).includes(kind);
}

export function FeedbackToJudgmentSheet({
  open,
  taskId,
  turnId,
  feedbackText,
  assetId,
  assetVersion,
  judgmentId,
  initialProposal = null,
  onClose,
  onConfirmed,
  onOpenInStudio,
}: FeedbackToJudgmentSheetProps) {
  const { t, i18n } = useTranslation();
  const lang = i18n.resolvedLanguage || i18n.language || "zh";
  const uid = useId().replace(/:/g, "");

  const [triageMode, setTriageMode] = useState<FeedbackTriageMode>("lasting_judgment");
  const [loading, setLoading] = useState(false);
  const [proposal, setProposal] = useState<FeedbackProposal | null>(initialProposal);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [confirmedResult, setConfirmedResult] = useState<ConfirmProposalResult | null>(null);

  const [title, setTitle] = useState("");
  const [question, setQuestion] = useState("");
  const [judgment, setJudgment] = useState("");
  const [conditions, setConditions] = useState("");
  const [why, setWhy] = useState("");
  const [form, setForm] = useState<"conclusion" | "rule">("rule");
  const [answerKind, setAnswerKind] = useState("guidance");
  const [version, setVersion] = useState("1.0.0");
  const [note, setNote] = useState("");

  const syncFormFromProposal = (next: FeedbackProposal) => {
    setProposal(next);
    setTitle(next.draft.title || "");
    setQuestion(next.draft.question || "");
    setJudgment(next.draft.judgment || "");
    setConditions(next.draft.conditions || "");
    setWhy(next.draft.why || "");
    setForm(next.draft.form === "conclusion" ? "conclusion" : "rule");
    setAnswerKind(next.draft.answer_kind || "guidance");
    setVersion(next.draft.version || next.target.target_version || "1.0.0");
    setNote("");
  };

  const fetchProposal = async () => {
    setLoading(true);
    setError("");
    setConfirmedResult(null);
    try {
      const result = await proposeJudgmentFromFeedback({
        task_id: taskId,
        turn_id: turnId,
        feedback_text: feedbackText,
        asset_id: assetId,
        asset_version: assetVersion,
        judgment_id: judgmentId,
        language: lang,
      });
      if (!result.ok || !result.proposal) {
        setError(result.error || t("kdnaStudio.feedback.loadFailed"));
        setProposal(null);
        return;
      }
      syncFormFromProposal(result.proposal);
    } catch {
      setError(t("kdnaStudio.feedback.loadFailed"));
      setProposal(null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    setTriageMode("lasting_judgment");
    setConfirmedResult(null);
    setError("");
    if (initialProposal) {
      syncFormFromProposal(initialProposal);
      return;
    }
    void fetchProposal();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, taskId, turnId, feedbackText, assetId, assetVersion, judgmentId, initialProposal]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const isRevise = proposal?.mode === "revise_existing";
  const changedDiffs = (proposal?.diff || []).filter((item) => item.changed);

  const handleConfirm = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!proposal || saving) return;
    if (!title.trim() || !question.trim() || !judgment.trim()) {
      setError(t("kdnaStudio.feedback.requiredError"));
      return;
    }
    setSaving(true);
    setError("");
    try {
      const result = await confirmJudgmentProposal(proposal.proposal_id, {
        confirmed_by_user: true,
        language: lang,
        note: note.trim() || undefined,
        edited_fields: {
          title: title.trim(),
          question: question.trim(),
          judgment: judgment.trim(),
          conditions: conditions.trim(),
          why: why.trim(),
          form,
          answer_kind: answerKind,
          version: version.trim(),
        },
      });
      if (!result.ok) {
        setError(result.error || t("kdnaStudio.feedback.saveFailed"));
        return;
      }
      setConfirmedResult(result);
      onConfirmed?.(result);
    } catch {
      setError(t("kdnaStudio.feedback.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const handleDiscard = async () => {
    if (proposal && !saving) {
      try {
        await discardJudgmentProposal(proposal.proposal_id);
      } catch {
        // Closing cleanly even if discard fails; nothing was written to .kdna.
      }
    }
    onClose();
  };

  const handleOpenInStudio = () => {
    const resolvedAssetId = proposal?.target.asset_id || assetId;
    const resolvedVersion = proposal?.target.base_version || assetVersion;
    const seed: CreationStudioSeed = {
      startingPath: isRevise && resolvedAssetId ? "revise_or_derive" : "interview",
      sourceAssetId: isRevise ? resolvedAssetId : undefined,
      sourceAssetVersion: isRevise ? resolvedVersion || undefined : undefined,
      sourceAssetTitle: title.trim() || proposal?.target.asset_title || undefined,
      openingText: [
        proposal?.provenance.feedback_text || feedbackText,
        judgment.trim(),
      ]
        .filter(Boolean)
        .join("\n\n"),
      revisionMode: isRevise ? "revise" : undefined,
    };
    onOpenInStudio?.(seed);
    if (typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent("coworker:open-creation-studio", { detail: seed }));
    }
    onClose();
  };

  const labelForAnswerKind = (kind: string): string =>
    isCoreAnswerKind(kind) ? t(`kdnaStudio.feedback.answerKinds.${kind}`) : kind;

  const answerKindOptions =
    answerKind && !isCoreAnswerKind(answerKind)
      ? [answerKind, ...CORE_ANSWER_KIND_OPTIONS]
      : [...CORE_ANSWER_KIND_OPTIONS];

  return (
    <div
      className="kdna-feedback-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby={`${uid}-heading`}
      data-testid="kdna-feedback-sheet"
    >
      <div className="kdna-feedback-drawer">
        <header className="kdna-feedback-header">
          <div className="kdna-feedback-header-title">
            <h2 id={`${uid}-heading`}>{t("kdnaStudio.feedback.heading")}</h2>
            {proposal && triageMode === "lasting_judgment" && (
              <span className="kdna-feedback-mode-badge" data-testid="kdna-feedback-mode">
                {isRevise
                  ? t("kdnaStudio.feedback.modeRevise", {
                      from: proposal.target.base_version || "1.0.0",
                      to: version || proposal.target.target_version,
                    })
                  : t("kdnaStudio.feedback.modeCreate", { version: version || "1.0.0" })}
              </span>
            )}
          </div>
          <button
            type="button"
            className="kdna-feedback-close"
            aria-label={t("kdnaStudio.feedback.closeLabel")}
            onClick={onClose}
            data-testid="kdna-feedback-close"
          >
            <Icon name="x" size={16} />
          </button>
        </header>

        <div className="kdna-feedback-body">
          {/* 3-Way Feedback Triage Clarity */}
          {!confirmedResult?.ok && (
            <section className="kdna-feedback-triage" data-testid="kdna-feedback-triage">
              <div className="kdna-feedback-section-label">{t("kdnaStudio.feedback.triageLabel")}</div>
              <div className="kdna-feedback-triage-grid" role="radiogroup" aria-label={t("kdnaStudio.feedback.triageLabel")}>
                {(
                  [
                    ["once_only", "triageOnceTitle", "triageOnceHint", "once"],
                    ["one_time_exception", "triageExceptionTitle", "triageExceptionHint", "exception"],
                    ["lasting_judgment", "triageLastingTitle", "triageLastingHint", "lasting"],
                  ] as const
                ).map(([mode, titleKey, hintKey, tid]) => (
                  <button
                    key={mode}
                    type="button"
                    role="radio"
                    aria-checked={triageMode === mode}
                    className={`kdna-feedback-triage-card${triageMode === mode ? " is-active" : ""}`}
                    onClick={() => setTriageMode(mode)}
                    data-testid={`kdna-feedback-triage-${tid}`}
                  >
                    <strong>{t(`kdnaStudio.feedback.${titleKey}`)}</strong>
                    <small>{t(`kdnaStudio.feedback.${hintKey}`)}</small>
                  </button>
                ))}
              </div>
            </section>
          )}

          <section className="kdna-feedback-provenance" data-testid="kdna-feedback-provenance">
            <div className="kdna-feedback-section-label">{t("kdnaStudio.feedback.provenanceTitle")}</div>
            <blockquote>{proposal?.provenance.feedback_text || feedbackText}</blockquote>
            <div className="kdna-feedback-provenance-meta">
              <span>
                {t("kdnaStudio.feedback.taskLabel")}: <code>{proposal?.provenance.task_id || taskId}</code>
              </span>
              <span>
                {t("kdnaStudio.feedback.turnLabel")}: <code>{proposal?.provenance.turn_id || turnId}</code>
              </span>
              {proposal?.provenance.recorded_at && (
                <span>
                  {t("kdnaStudio.feedback.recordedLabel")}: <code>{proposal.provenance.recorded_at}</code>
                </span>
              )}
            </div>
          </section>

          {triageMode === "once_only" ? (
            <section className="kdna-feedback-triage-outcome" data-testid="kdna-feedback-once-panel">
              <p>{t("kdnaStudio.feedback.triageOnceBody")}</p>
            </section>
          ) : triageMode === "one_time_exception" ? (
            <section className="kdna-feedback-triage-outcome" data-testid="kdna-feedback-exception-panel">
              <p>{t("kdnaStudio.feedback.triageExceptionBody")}</p>
            </section>
          ) : (
            <>
              <p className="kdna-feedback-k14" data-testid="kdna-feedback-k14-notice">
                <Icon name="shield" size={14} />
                <span>{t("kdnaStudio.feedback.k14Banner")}</span>
              </p>

              {loading && (
                <p className="kdna-feedback-status" role="status">
                  {t("kdnaStudio.feedback.loading")}
                </p>
              )}

              {error && (
                <div className="kdna-feedback-error" role="alert" data-testid="kdna-feedback-error">
                  <span>{error}</span>
                  {!proposal && !loading && (
                    <button
                      type="button"
                      className="kdna-feedback-link-btn"
                      onClick={() => void fetchProposal()}
                    >
                      {t("kdnaStudio.feedback.retry")}
                    </button>
                  )}
                </div>
              )}

              {confirmedResult?.ok ? (
                <section
                  className="kdna-feedback-confirmed"
                  data-testid="kdna-feedback-confirmed"
                  role="status"
                >
                  <h3>{t("kdnaStudio.feedback.savedTitle")}</h3>
                  <p>
                    {confirmedResult.base_version
                      ? t("kdnaStudio.feedback.savedDetailRevise", {
                          assetId: confirmedResult.asset_id || proposal?.target.asset_id || "",
                          version: confirmedResult.version || version,
                          baseVersion: confirmedResult.base_version,
                        })
                      : t("kdnaStudio.feedback.savedDetailCreate", {
                          assetId: confirmedResult.asset_id || proposal?.target.asset_id || "",
                          version: confirmedResult.version || version,
                        })}
                  </p>
                  <div className="kdna-feedback-footer-actions">
                    <button
                      type="button"
                      className="kdna-feedback-primary"
                      onClick={onClose}
                      data-testid="kdna-feedback-done"
                    >
                      {t("kdnaStudio.feedback.done")}
                    </button>
                  </div>
                </section>
              ) : proposal ? (
                <>
                  {proposal.conflicts.length > 0 && (
                    <section className="kdna-feedback-alerts" data-testid="kdna-feedback-alerts">
                      <div className="kdna-feedback-section-label">
                        {t("kdnaStudio.feedback.alertsTitle")}
                      </div>
                      <ul>
                        {proposal.conflicts.map((alert, index) => (
                          <li key={`${alert.kind}-${index}`} data-severity={alert.severity}>
                            {alert.message}
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}

                  {isRevise && changedDiffs.length > 0 && (
                    <section className="kdna-feedback-diff" data-testid="kdna-feedback-diff">
                      <div className="kdna-feedback-section-label">
                        {t("kdnaStudio.feedback.diffTitle")}
                      </div>
                      <div className="kdna-feedback-diff-list">
                        {changedDiffs.map((row) => (
                          <div key={row.field} className="kdna-feedback-diff-row">
                            <span className="kdna-feedback-diff-field">{row.label}</span>
                            <div className="kdna-feedback-diff-pair">
                              <span className="kdna-feedback-diff-before">
                                <small>{t("kdnaStudio.feedback.diffBefore")}</small>
                                {row.before || t("kdnaStudio.feedback.diffEmpty")}
                              </span>
                              <span className="kdna-feedback-diff-after">
                                <small>{t("kdnaStudio.feedback.diffAfter")}</small>
                                {row.after || t("kdnaStudio.feedback.diffEmpty")}
                              </span>
                            </div>
                          </div>
                        ))}
                      </div>
                    </section>
                  )}

                  <form
                    id={`${uid}-form`}
                    className="kdna-feedback-form"
                    onSubmit={(event) => void handleConfirm(event)}
                    noValidate
                  >
                    <div className="kdna-feedback-section-label">
                      {t("kdnaStudio.feedback.formTitle")}
                    </div>

                    <label className="kdna-feedback-field">
                      <span>{t("kdnaStudio.feedback.titleLabel")}</span>
                      <input
                        type="text"
                        value={title}
                        onChange={(event) => setTitle(event.target.value)}
                        data-testid="kdna-feedback-title-input"
                      />
                    </label>

                    <label className="kdna-feedback-field">
                      <span>{t("kdnaStudio.feedback.questionLabel")}</span>
                      <input
                        type="text"
                        value={question}
                        onChange={(event) => setQuestion(event.target.value)}
                        data-testid="kdna-feedback-question-input"
                      />
                    </label>

                    <label className="kdna-feedback-field">
                      <span>{t("kdnaStudio.feedback.judgmentLabel")}</span>
                      <textarea
                        rows={3}
                        value={judgment}
                        onChange={(event) => setJudgment(event.target.value)}
                        data-testid="kdna-feedback-judgment-input"
                      />
                    </label>

                    <div className="kdna-feedback-row-2">
                      <label className="kdna-feedback-field">
                        <span>{t("kdnaStudio.feedback.conditionsLabel")}</span>
                        <input
                          type="text"
                          value={conditions}
                          onChange={(event) => setConditions(event.target.value)}
                          data-testid="kdna-feedback-conditions-input"
                        />
                      </label>
                      <label className="kdna-feedback-field">
                        <span>{t("kdnaStudio.feedback.whyLabel")}</span>
                        <input
                          type="text"
                          value={why}
                          onChange={(event) => setWhy(event.target.value)}
                          data-testid="kdna-feedback-why-input"
                        />
                      </label>
                    </div>

                    <div className="kdna-feedback-row-3">
                      <label className="kdna-feedback-field">
                        <span>{t("kdnaStudio.feedback.formLabel")}</span>
                        <select
                          value={form}
                          onChange={(event) =>
                            setForm(event.target.value === "conclusion" ? "conclusion" : "rule")
                          }
                          data-testid="kdna-feedback-form-select"
                        >
                          <option value="rule">{t("kdnaStudio.feedback.formRule")}</option>
                          <option value="conclusion">{t("kdnaStudio.feedback.formConclusion")}</option>
                        </select>
                      </label>
                      <label className="kdna-feedback-field">
                        <span>{t("kdnaStudio.feedback.answerKindLabel")}</span>
                        <select
                          value={answerKind}
                          onChange={(event) => setAnswerKind(event.target.value)}
                          data-testid="kdna-feedback-kind-select"
                        >
                          {answerKindOptions.map((kind) => (
                            <option key={kind} value={kind}>
                              {labelForAnswerKind(kind)}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="kdna-feedback-field">
                        <span>{t("kdnaStudio.feedback.versionLabel")}</span>
                        <input
                          type="text"
                          value={version}
                          onChange={(event) => setVersion(event.target.value)}
                          data-testid="kdna-feedback-version-input"
                        />
                      </label>
                    </div>

                    <label className="kdna-feedback-field">
                      <span>{t("kdnaStudio.feedback.noteLabel")}</span>
                      <input
                        type="text"
                        value={note}
                        placeholder={t("kdnaStudio.feedback.notePlaceholder")}
                        onChange={(event) => setNote(event.target.value)}
                        data-testid="kdna-feedback-note-input"
                      />
                    </label>
                  </form>
                </>
              ) : null}
            </>
          )}
        </div>

        {!confirmedResult?.ok && (
          <footer className="kdna-feedback-footer">
            <div className="kdna-feedback-footer-left">
              {triageMode === "lasting_judgment" && proposal && (
                <>
                  <button
                    type="button"
                    className="kdna-feedback-text-btn"
                    onClick={() => void handleDiscard()}
                    disabled={saving}
                    data-testid="kdna-feedback-discard"
                  >
                    {t("kdnaStudio.feedback.discard")}
                  </button>
                  <button
                    type="button"
                    className="kdna-feedback-studio-link"
                    onClick={handleOpenInStudio}
                    disabled={saving}
                    data-testid="kdna-feedback-open-studio"
                  >
                    <Icon name="pencil" size={13} />
                    <span>{t("kdnaStudio.feedback.openInStudio")}</span>
                  </button>
                </>
              )}
            </div>
            <div className="kdna-feedback-footer-actions">
              {triageMode === "once_only" ? (
                <button
                  type="button"
                  className="kdna-feedback-primary"
                  onClick={() => void handleDiscard()}
                  data-testid="kdna-feedback-triage-apply"
                >
                  {t("kdnaStudio.feedback.triageOnceConfirm")}
                </button>
              ) : triageMode === "one_time_exception" ? (
                <button
                  type="button"
                  className="kdna-feedback-primary"
                  onClick={() => void handleDiscard()}
                  data-testid="kdna-feedback-triage-apply"
                >
                  {t("kdnaStudio.feedback.triageExceptionConfirm")}
                </button>
              ) : (
                <>
                  <button
                    type="button"
                    className="kdna-feedback-secondary"
                    onClick={onClose}
                    disabled={saving}
                    data-testid="kdna-feedback-cancel"
                  >
                    {t("kdnaStudio.feedback.cancel")}
                  </button>
                  <button
                    type="submit"
                    form={`${uid}-form`}
                    className="kdna-feedback-primary"
                    disabled={!proposal || loading || saving}
                    data-testid="kdna-feedback-confirm"
                  >
                    {saving
                      ? t("kdnaStudio.feedback.saving")
                      : isRevise
                        ? t("kdnaStudio.feedback.confirmRevise")
                        : t("kdnaStudio.feedback.confirmCreate")}
                  </button>
                </>
              )}
            </div>
          </footer>
        )}
      </div>
    </div>
  );
}
