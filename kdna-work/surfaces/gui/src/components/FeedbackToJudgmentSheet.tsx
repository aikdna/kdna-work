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
import "./FeedbackToJudgmentSheet.css";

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
};

const CORE_ANSWER_KIND_OPTIONS = [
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

type SheetCopy = {
  heading: string;
  closeLabel: string;
  modeRevise: (from: string, to: string) => string;
  modeCreate: (version: string) => string;
  loading: string;
  loadFailed: string;
  retry: string;
  k14Banner: string;
  provenanceTitle: string;
  taskLabel: string;
  turnLabel: string;
  recordedLabel: string;
  alertsTitle: string;
  diffTitle: string;
  diffBefore: string;
  diffAfter: string;
  diffEmpty: string;
  formTitle: string;
  titleLabel: string;
  questionLabel: string;
  judgmentLabel: string;
  conditionsLabel: string;
  whyLabel: string;
  formLabel: string;
  formRule: string;
  formConclusion: string;
  answerKindLabel: string;
  versionLabel: string;
  noteLabel: string;
  notePlaceholder: string;
  cancel: string;
  discard: string;
  confirmRevise: string;
  confirmCreate: string;
  saving: string;
  requiredError: string;
  saveFailed: string;
  savedTitle: string;
  savedDetail: (assetId: string, version: string, baseVersion?: string | null) => string;
  done: string;
};

function getSheetCopy(lang: string): SheetCopy {
  if (lang.toLowerCase().startsWith("zh")) {
    return {
      heading: "将这条要求沉淀为长期判断",
      closeLabel: "关闭抽屉",
      modeRevise: (from, to) => `修订现有判断 · ${from} → ${to}`,
      modeCreate: (version) => `新建判断资产 · ${version}`,
      loading: "正在整理候选判断提案…",
      loadFailed: "未能生成候选提案，请重试。",
      retry: "重新生成",
      k14Banner: "仅在你点击下方确认按钮后才会写入新的 .kdna 版本；旧版本原件保持不变。",
      provenanceTitle: "反馈出处",
      taskLabel: "任务",
      turnLabel: "轮次",
      recordedLabel: "记录时间",
      alertsTitle: "冲突与例外提醒",
      diffTitle: "与上一版本的差异预览",
      diffBefore: "原版",
      diffAfter: "新提案",
      diffEmpty: "（空）",
      formTitle: "核对并编辑判断内容",
      titleLabel: "作品名称",
      questionLabel: "针对什么问题",
      judgmentLabel: "长期判断表述",
      conditionsLabel: "适用范围与条件",
      whyLabel: "判断依据",
      formLabel: "判断形态",
      formRule: "规则（rule）",
      formConclusion: "结论（conclusion）",
      answerKindLabel: "回答类型",
      versionLabel: "保存版本",
      noteLabel: "修订说明（可选）",
      notePlaceholder: "记录为什么做这次调整",
      cancel: "稍后再说",
      discard: "放弃提案",
      confirmRevise: "确认保存为新版本",
      confirmCreate: "确认保存为新判断",
      saving: "正在保存…",
      requiredError: "作品名称、问题与判断表述均不能为空。",
      saveFailed: "保存失败，你的修改仍保留在当前表单中。",
      savedTitle: "已确认保存为新版本",
      savedDetail: (assetId, version, baseVersion) =>
        baseVersion
          ? `已生成 ${assetId} 版本 ${version}，原版本 ${baseVersion} 保持完整不动。`
          : `已创建 ${assetId} 版本 ${version} 并入库。`,
      done: "完成",
    };
  }
  return {
    heading: "Save this requirement as a lasting judgment",
    closeLabel: "Close sheet",
    modeRevise: (from, to) => `Revise existing judgment · ${from} → ${to}`,
    modeCreate: (version) => `Create new judgment asset · ${version}`,
    loading: "Preparing structured judgment proposal…",
    loadFailed: "Could not prepare a draft proposal. Please try again.",
    retry: "Retry",
    k14Banner: "Nothing is written to .kdna until you explicitly click confirm below; previous versions stay untouched.",
    provenanceTitle: "Feedback provenance",
    taskLabel: "Task",
    turnLabel: "Turn",
    recordedLabel: "Recorded",
    alertsTitle: "Conflict and exception alerts",
    diffTitle: "Diff against previous version",
    diffBefore: "Before",
    diffAfter: "Proposed",
    diffEmpty: "(empty)",
    formTitle: "Review and refine the proposal",
    titleLabel: "Asset title",
    questionLabel: "Focus question",
    judgmentLabel: "Judgment statement",
    conditionsLabel: "Scope & conditions",
    whyLabel: "Rationale",
    formLabel: "Form",
    formRule: "Rule",
    formConclusion: "Conclusion",
    answerKindLabel: "Answer kind",
    versionLabel: "Target version",
    noteLabel: "Revision note (optional)",
    notePlaceholder: "Briefly note why this judgment is updated",
    cancel: "Not now",
    discard: "Discard proposal",
    confirmRevise: "Confirm and save new version",
    confirmCreate: "Confirm and create judgment",
    saving: "Saving…",
    requiredError: "Title, question, and judgment statement are required.",
    saveFailed: "Could not save the new version; your edits are preserved.",
    savedTitle: "Saved as a new version",
    savedDetail: (assetId, version, baseVersion) =>
      baseVersion
        ? `Saved ${assetId} version ${version}. Previous version ${baseVersion} remains unchanged.`
        : `Created ${assetId} version ${version} in your library.`,
    done: "Done",
  };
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
}: FeedbackToJudgmentSheetProps) {
  const { i18n } = useTranslation();
  const lang = i18n.resolvedLanguage || i18n.language || "zh";
  const copy = getSheetCopy(lang);
  const uid = useId().replace(/:/g, "");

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
        setError(result.error || copy.loadFailed);
        setProposal(null);
        return;
      }
      syncFormFromProposal(result.proposal);
    } catch {
      setError(copy.loadFailed);
      setProposal(null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) return;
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

  const handleConfirm = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!proposal || saving) return;
    if (!title.trim() || !question.trim() || !judgment.trim()) {
      setError(copy.requiredError);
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
        setError(result.error || copy.saveFailed);
        return;
      }
      setConfirmedResult(result);
      onConfirmed?.(result);
    } catch {
      setError(copy.saveFailed);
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

  const isRevise = proposal?.mode === "revise_existing";
  const changedDiffs = (proposal?.diff || []).filter((item) => item.changed);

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
            <h2 id={`${uid}-heading`}>{copy.heading}</h2>
            {proposal && (
              <span className="kdna-feedback-mode-badge" data-testid="kdna-feedback-mode">
                {isRevise
                  ? copy.modeRevise(proposal.target.base_version || "1.0.0", version || proposal.target.target_version)
                  : copy.modeCreate(version || "1.0.0")}
              </span>
            )}
          </div>
          <button
            type="button"
            className="kdna-feedback-close"
            aria-label={copy.closeLabel}
            onClick={onClose}
            data-testid="kdna-feedback-close"
          >
            <Icon name="x" size={16} />
          </button>
        </header>

        <div className="kdna-feedback-body">
          <p className="kdna-feedback-k14" data-testid="kdna-feedback-k14-notice">
            <Icon name="shield" size={14} />
            <span>{copy.k14Banner}</span>
          </p>

          <section className="kdna-feedback-provenance" data-testid="kdna-feedback-provenance">
            <div className="kdna-feedback-section-label">{copy.provenanceTitle}</div>
            <blockquote>{proposal?.provenance.feedback_text || feedbackText}</blockquote>
            <div className="kdna-feedback-provenance-meta">
              <span>{copy.taskLabel}: <code>{proposal?.provenance.task_id || taskId}</code></span>
              <span>{copy.turnLabel}: <code>{proposal?.provenance.turn_id || turnId}</code></span>
              {proposal?.provenance.recorded_at && (
                <span>{copy.recordedLabel}: <code>{proposal.provenance.recorded_at}</code></span>
              )}
            </div>
          </section>

          {loading && <p className="kdna-feedback-status" role="status">{copy.loading}</p>}

          {error && (
            <div className="kdna-feedback-error" role="alert" data-testid="kdna-feedback-error">
              <span>{error}</span>
              {!proposal && !loading && (
                <button type="button" className="kdna-feedback-link-btn" onClick={() => void fetchProposal()}>
                  {copy.retry}
                </button>
              )}
            </div>
          )}

          {confirmedResult?.ok ? (
            <section className="kdna-feedback-confirmed" data-testid="kdna-feedback-confirmed" role="status">
              <h3>{copy.savedTitle}</h3>
              <p>
                {copy.savedDetail(
                  confirmedResult.asset_id || proposal?.target.asset_id || "",
                  confirmedResult.version || version,
                  confirmedResult.base_version,
                )}
              </p>
              <div className="kdna-feedback-footer-actions">
                <button type="button" className="kdna-feedback-primary" onClick={onClose} data-testid="kdna-feedback-done">
                  {copy.done}
                </button>
              </div>
            </section>
          ) : proposal ? (
            <>
              {proposal.conflicts.length > 0 && (
                <section className="kdna-feedback-alerts" data-testid="kdna-feedback-alerts">
                  <div className="kdna-feedback-section-label">{copy.alertsTitle}</div>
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
                  <div className="kdna-feedback-section-label">{copy.diffTitle}</div>
                  <div className="kdna-feedback-diff-list">
                    {changedDiffs.map((row) => (
                      <div key={row.field} className="kdna-feedback-diff-row">
                        <span className="kdna-feedback-diff-field">{row.label}</span>
                        <div className="kdna-feedback-diff-pair">
                          <span className="kdna-feedback-diff-before">
                            <small>{copy.diffBefore}</small>
                            {row.before || copy.diffEmpty}
                          </span>
                          <span className="kdna-feedback-diff-after">
                            <small>{copy.diffAfter}</small>
                            {row.after || copy.diffEmpty}
                          </span>
                        </div>
                      </div>
                    ))}
                  </div>
                </section>
              )}

              <form id={`${uid}-form`} className="kdna-feedback-form" onSubmit={(event) => void handleConfirm(event)} noValidate>
                <div className="kdna-feedback-section-label">{copy.formTitle}</div>

                <label className="kdna-feedback-field">
                  <span>{copy.titleLabel}</span>
                  <input
                    type="text"
                    value={title}
                    onChange={(event) => setTitle(event.target.value)}
                    data-testid="kdna-feedback-title-input"
                  />
                </label>

                <label className="kdna-feedback-field">
                  <span>{copy.questionLabel}</span>
                  <input
                    type="text"
                    value={question}
                    onChange={(event) => setQuestion(event.target.value)}
                    data-testid="kdna-feedback-question-input"
                  />
                </label>

                <label className="kdna-feedback-field">
                  <span>{copy.judgmentLabel}</span>
                  <textarea
                    rows={3}
                    value={judgment}
                    onChange={(event) => setJudgment(event.target.value)}
                    data-testid="kdna-feedback-judgment-input"
                  />
                </label>

                <div className="kdna-feedback-row-2">
                  <label className="kdna-feedback-field">
                    <span>{copy.conditionsLabel}</span>
                    <input
                      type="text"
                      value={conditions}
                      onChange={(event) => setConditions(event.target.value)}
                      data-testid="kdna-feedback-conditions-input"
                    />
                  </label>
                  <label className="kdna-feedback-field">
                    <span>{copy.whyLabel}</span>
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
                    <span>{copy.formLabel}</span>
                    <select
                      value={form}
                      onChange={(event) => setForm(event.target.value === "conclusion" ? "conclusion" : "rule")}
                      data-testid="kdna-feedback-form-select"
                    >
                      <option value="rule">{copy.formRule}</option>
                      <option value="conclusion">{copy.formConclusion}</option>
                    </select>
                  </label>
                  <label className="kdna-feedback-field">
                    <span>{copy.answerKindLabel}</span>
                    <select
                      value={answerKind}
                      onChange={(event) => setAnswerKind(event.target.value)}
                      data-testid="kdna-feedback-kind-select"
                    >
                      {(answerKind && !(CORE_ANSWER_KIND_OPTIONS as readonly string[]).includes(answerKind)
                        ? [answerKind, ...CORE_ANSWER_KIND_OPTIONS]
                        : CORE_ANSWER_KIND_OPTIONS
                      ).map((kind) => (
                        <option key={kind} value={kind}>{kind}</option>
                      ))}
                    </select>
                  </label>
                  <label className="kdna-feedback-field">
                    <span>{copy.versionLabel}</span>
                    <input
                      type="text"
                      value={version}
                      onChange={(event) => setVersion(event.target.value)}
                      data-testid="kdna-feedback-version-input"
                    />
                  </label>
                </div>

                <label className="kdna-feedback-field">
                  <span>{copy.noteLabel}</span>
                  <input
                    type="text"
                    value={note}
                    placeholder={copy.notePlaceholder}
                    onChange={(event) => setNote(event.target.value)}
                    data-testid="kdna-feedback-note-input"
                  />
                </label>
              </form>
            </>
          ) : null}
        </div>

        {!confirmedResult?.ok && (
          <footer className="kdna-feedback-footer">
            <div className="kdna-feedback-footer-left">
              {proposal && (
                <button
                  type="button"
                  className="kdna-feedback-text-btn"
                  onClick={() => void handleDiscard()}
                  disabled={saving}
                  data-testid="kdna-feedback-discard"
                >
                  {copy.discard}
                </button>
              )}
            </div>
            <div className="kdna-feedback-footer-actions">
              <button
                type="button"
                className="kdna-feedback-secondary"
                onClick={onClose}
                disabled={saving}
                data-testid="kdna-feedback-cancel"
              >
                {copy.cancel}
              </button>
              <button
                type="submit"
                form={`${uid}-form`}
                className="kdna-feedback-primary"
                disabled={!proposal || loading || saving}
                data-testid="kdna-feedback-confirm"
              >
                {saving ? copy.saving : isRevise ? copy.confirmRevise : copy.confirmCreate}
              </button>
            </div>
          </footer>
        )}
      </div>
    </div>
  );
}
