import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  decideDeliverableRevision,
  getDeliverableDiff,
  type DeliverableDecisionAction,
  type DeliverableDecisionResult,
  type DeliverableDiff,
  type DeliverableRevision,
  type DeliverableStack,
  type ReviewEvidenceChip,
} from "../api/projectDeliverables";
import { TextDiffView } from "./TextDiffView";
import "./DeliverableReviewCard.css";

export interface DeliverableReviewCardProps {
  projectId: string;
  stack: DeliverableStack;
  readOnly?: boolean;
  busy?: boolean;
  onOpenRevision?: (revision: DeliverableRevision) => void;
  onOpenReview?: (revision: DeliverableRevision) => void;
  onLoadDiff?: (
    deliverableId: string,
    fromRevisionId: string,
    toRevisionId: string,
  ) => Promise<DeliverableDiff>;
  onSubmitDecision?: (
    deliverableId: string,
    payload: {
      action: DeliverableDecisionAction;
      revision_id: string;
      attempt_id: string;
      sha256: string;
      feedback?: string;
    },
  ) => Promise<DeliverableDecisionResult>;
  onDecisionRecorded?: (result: DeliverableDecisionResult) => void;
}

function shortHash(sha256: string): string {
  return sha256 ? sha256.slice(0, 10) : "";
}

function formatDate(ts: number, locale: string): string {
  if (!Number.isFinite(ts) || ts <= 0) return "";
  return new Date(ts * 1000).toLocaleString(locale, { dateStyle: "medium", timeStyle: "short" });
}

export function DeliverableReviewCard({
  projectId,
  stack,
  readOnly = false,
  busy = false,
  onOpenRevision,
  onOpenReview,
  onLoadDiff,
  onSubmitDecision,
  onDecisionRecorded,
}: DeliverableReviewCardProps) {
  const { i18n } = useTranslation();
  const locale = i18n.resolvedLanguage || i18n.language || "zh";
  const isEn = locale.toLowerCase().startsWith("en");

  const [selectedRevisionId, setSelectedRevisionId] = useState<string>(stack.active_revision_id);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [diffOpen, setDiffOpen] = useState(false);
  const [loadedDiff, setLoadedDiff] = useState<DeliverableDiff | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffError, setDiffError] = useState("");
  const [selectedChip, setSelectedChip] = useState<ReviewEvidenceChip | null>(null);

  // Version-bound action drawer state (return feedback or rollback confirmation)
  const [pendingAction, setPendingAction] = useState<{
    action: DeliverableDecisionAction;
    target: DeliverableRevision;
  } | null>(null);
  const [feedback, setFeedback] = useState("");
  const [saving, setSaving] = useState(false);
  const [actionError, setActionError] = useState("");

  const selected =
    stack.revisions.find((r) => r.revision_id === selectedRevisionId) || stack.active_revision;
  const selectedIndex = stack.revisions.findIndex((r) => r.revision_id === selected.revision_id);
  const previousRevision = selectedIndex > 0 ? stack.revisions[selectedIndex - 1] : null;
  const supersededRevisions = stack.revisions.filter(
    (r) => r.revision_id !== stack.active_revision_id,
  );

  const draftLabel = (rev: DeliverableRevision) => (isEn ? rev.draft_label_en : rev.draft_label_zh);

  const stackStatusBadge = () => {
    switch (stack.stack_status) {
      case "pending":
        return { tone: "pending", text: isEn ? "Awaiting decision" : "待你拍板" };
      case "accepted":
        return { tone: "ok", text: isEn ? "Finalized" : "已定稿" };
      case "returned":
        return { tone: "warn", text: isEn ? "Returned for revision" : "已退回修订" };
      case "rolled_back":
        return { tone: "info", text: isEn ? "Rolled back" : "已回退启用旧稿" };
      case "awaiting_review":
        return { tone: "muted", text: isEn ? "Under review" : "独立复核中" };
      default:
        return { tone: "muted", text: isEn ? "Recorded" : "已登记" };
    }
  };

  const reviewBadge = (rev: DeliverableRevision) => {
    const r = rev.review;
    if (r.status === "assessment_recorded" && r.evidence_linked) {
      const countText =
        r.total_check_count > 0
          ? isEn
            ? `Verified (${r.verified_check_count}/${r.total_check_count} checks)`
            : `已核验（${r.verified_check_count}/${r.total_check_count} 项证据已对应）`
          : isEn
            ? "Verified with host evidence"
            : "已核验 · 宿主实证已对应";
      return { tone: "ok", text: countText };
    }
    if (r.status === "needs_work") {
      return { tone: "danger", text: isEn ? "Issues found in review" : "复核发现问题" };
    }
    if (r.status === "unverified") {
      return {
        tone: "warn",
        text: isEn ? "Unverified evidence" : "验证不足",
      };
    }
    if (r.status === "in_progress") {
      return { tone: "muted", text: isEn ? "Independent review running" : "独立复核进行中" };
    }
    if (r.status === "member_accepted") {
      return { tone: "ok", text: isEn ? "Member review passed" : "成员复核通过" };
    }
    return { tone: "muted", text: isEn ? "Not independently reviewed" : "尚未独立复核" };
  };

  const activeDiff: DeliverableDiff | null =
    loadedDiff && loadedDiff.to_revision_id === selected.revision_id
      ? loadedDiff
      : selected.diff_from_previous;

  const handleToggleDiff = async () => {
    if (diffOpen) {
      setDiffOpen(false);
      return;
    }
    setDiffOpen(true);
    if (activeDiff && activeDiff.available) return;
    if (!previousRevision) return;
    setDiffLoading(true);
    setDiffError("");
    try {
      const result = onLoadDiff
        ? await onLoadDiff(stack.deliverable_id, previousRevision.revision_id, selected.revision_id)
        : await getDeliverableDiff(projectId, stack.deliverable_id, {
            from_revision_id: previousRevision.revision_id,
            to_revision_id: selected.revision_id,
          });
      setLoadedDiff(result);
    } catch (err) {
      setDiffError(
        err instanceof Error && err.message
          ? err.message
          : isEn
            ? "Failed to load diff."
            : "暂时无法加载版本差异。",
      );
    } finally {
      setDiffLoading(false);
    }
  };

  const selectRevision = (rev: DeliverableRevision) => {
    setSelectedRevisionId(rev.revision_id);
    setSelectedChip(null);
    setDiffOpen(false);
    setLoadedDiff(null);
    setDiffError("");
    setPendingAction(null);
    setActionError("");
  };

  const beginAction = (action: DeliverableDecisionAction, target: DeliverableRevision) => {
    setActionError("");
    setFeedback("");
    setPendingAction({ action, target });
  };

  const confirmPendingAction = async () => {
    if (!pendingAction || saving || busy || readOnly) return;
    const { action, target } = pendingAction;
    if (action === "return" && !feedback.trim()) return;
    setSaving(true);
    setActionError("");
    try {
      const payload = {
        action,
        revision_id: target.revision_id,
        attempt_id: target.attempt_id,
        sha256: target.sha256,
        feedback: feedback.trim(),
      };
      const result = onSubmitDecision
        ? await onSubmitDecision(stack.deliverable_id, payload)
        : await decideDeliverableRevision(projectId, stack.deliverable_id, payload);
      setPendingAction(null);
      setFeedback("");
      setSelectedRevisionId(result.stack.active_revision_id);
      onDecisionRecorded?.(result);
    } catch (err) {
      const code = err instanceof Error ? err.message : "";
      const friendly =
        code === "project_deliverable_version_mismatch" || code === "project_deliverable_snapshot_changed"
          ? isEn
            ? "Target revision changed on disk. Refresh and verify before deciding."
            : "目标稿件版本或校验摘要已变化，请刷新核对后再操作。"
          : isEn
            ? "Could not save decision. Please retry."
            : "决定未能保存，请刷新核对后重试。";
      setActionError(friendly);
    } finally {
      setSaving(false);
    }
  };

  const statusPill = stackStatusBadge();
  const revPill = reviewBadge(selected);
  const canAct = !readOnly && !busy && !saving;

  return (
    <article
      className="deliverable-review-card"
      data-testid={`deliverable-card-${stack.deliverable_id}`}
      aria-label={stack.name}
    >
      <header className="drc-header">
        <div className="drc-title-group">
          <h3 className="drc-name">{stack.name}</h3>
          <span className="drc-draft-pill" data-testid="drc-draft-pill">
            {draftLabel(selected)}
            {selected.revision_id === stack.active_revision_id
              ? stack.stack_status === "rolled_back"
                ? isEn
                  ? " · Active (Rolled back)"
                  : " · 当前启用（已回退）"
                : isEn
                  ? " · Latest"
                  : " · 最新"
              : isEn
                ? " · Historical"
                : " · 历史旧稿"}
          </span>
          <span className={`drc-status-pill drc-tone--${statusPill.tone}`} data-testid="drc-stack-status">
            {statusPill.text}
          </span>
        </div>
        <div className="drc-meta">
          <span>{selected.author_name}</span>
          {selected.delivered_at > 0 && <span>{formatDate(selected.delivered_at, locale)}</span>}
          <code className="drc-hash" title={selected.sha256}>
            sha256:{shortHash(selected.sha256)}
          </code>
          {stack.superseded_count > 0 && (
            <span className="drc-stack-count">
              {isEn ? `${stack.revision_count} drafts total` : `共 ${stack.revision_count} 稿`}
            </span>
          )}
        </div>
      </header>

      {/* Host-verified review badge & clickable E1/E2 evidence chips */}
      <section className="drc-review-strip" aria-label={isEn ? "Independent review verification" : "独立复核与证据"}>
        <div className="drc-review-row">
          <span className={`drc-verify-badge drc-tone--${revPill.tone}`} data-testid="drc-review-badge">
            {revPill.text}
          </span>
          {selected.review.reviewer_name && (
            <span className="drc-reviewer-name">
              {isEn ? `Reviewer: ${selected.review.reviewer_name}` : `复核人：${selected.review.reviewer_name}`}
            </span>
          )}
          {selected.review.link_reason_text && !selected.review.evidence_linked && (
            <span className="drc-link-note">{selected.review.link_reason_text}</span>
          )}
        </div>

        {selected.review.evidence_catalog.length > 0 && (
          <div className="drc-evidence-chips" data-testid="drc-evidence-chips">
            <span className="drc-evidence-label">
              {isEn ? "Host evidence:" : "宿主实证："}
            </span>
            {selected.review.evidence_catalog.map((chip) => {
              const active = selectedChip?.short_id === chip.short_id;
              return (
                <button
                  key={chip.short_id}
                  type="button"
                  className={`drc-evidence-chip ${active ? "is-selected" : ""}`}
                  aria-pressed={active}
                  data-testid={`evidence-chip-${chip.short_id}`}
                  onClick={() => setSelectedChip(active ? null : chip)}
                >
                  <span className="drc-chip-id">{chip.short_id}</span>
                  <span className="drc-chip-summary">
                    {isEn ? chip.summary_en : chip.summary_zh}
                  </span>
                </button>
              );
            })}
          </div>
        )}

        {selectedChip && (
          <div className="drc-evidence-inspector" data-testid="drc-evidence-inspector" role="region">
            <div className="drc-inspector-head">
              <strong>
                {selectedChip.short_id} · {isEn ? selectedChip.summary_en : selectedChip.summary_zh}
              </strong>
              <button
                type="button"
                className="drc-link-btn"
                onClick={() => setSelectedChip(null)}
              >
                {isEn ? "Close" : "收起"}
              </button>
            </div>
            <dl className="drc-inspector-grid">
              <dt>{isEn ? "Tool" : "核验动作"}</dt>
              <dd>
                <code>{selectedChip.tool_name}</code> ({selectedChip.kind})
              </dd>
              {selectedChip.target_path && (
                <>
                  <dt>{isEn ? "Target" : "核验对象"}</dt>
                  <dd>
                    <code>{selectedChip.target_path}</code>
                  </dd>
                </>
              )}
              {selectedChip.sha256 && (
                <>
                  <dt>{isEn ? "SHA-256" : "SHA-256 摘要"}</dt>
                  <dd>
                    <code data-testid="drc-chip-sha256">{selectedChip.sha256}</code>
                  </dd>
                </>
              )}
              <dt>{isEn ? "Host call ID" : "原始调用号"}</dt>
              <dd>
                <code>{selectedChip.raw_call_id}</code>
              </dd>
            </dl>
          </div>
        )}
      </section>

      {/* Recorded decision callout if present */}
      {selected.decision && (
        <div className="drc-decision-note" data-testid="drc-decision-note">
          <strong>
            {selected.decision.action === "accept"
              ? isEn
                ? `Finalized ${draftLabel(selected)}`
                : `已定稿接受 ${draftLabel(selected)}`
              : selected.decision.action === "rollback"
                ? isEn
                  ? `Rolled back to ${draftLabel(selected)}`
                  : `已回退启用 ${draftLabel(selected)}`
                : isEn
                  ? `Returned ${draftLabel(selected)} for revision`
                  : `已退回 ${draftLabel(selected)} 要求修订`}
          </strong>
          {selected.decision.at > 0 && (
            <span className="drc-meta-inline">{formatDate(selected.decision.at, locale)}</span>
          )}
          {selected.decision.feedback && (
            <p className="drc-decision-feedback">{selected.decision.feedback}</p>
          )}
        </div>
      )}

      {/* One-click diff against previous draft */}
      {previousRevision && (
        <div className="drc-diff-section">
          <button
            type="button"
            className="drc-diff-toggle"
            aria-expanded={diffOpen}
            data-testid="drc-toggle-diff"
            onClick={() => void handleToggleDiff()}
          >
            {diffOpen
              ? isEn
                ? `Hide diff vs ${draftLabel(previousRevision)}`
                : `收起与${draftLabel(previousRevision)}的对比`
              : activeDiff && activeDiff.available
                ? isEn
                  ? `Compare with ${draftLabel(previousRevision)} (+${activeDiff.added_lines} / -${activeDiff.removed_lines})`
                  : `对比${draftLabel(previousRevision)}（+${activeDiff.added_lines} / -${activeDiff.removed_lines} 行）`
                : isEn
                  ? `Compare with ${draftLabel(previousRevision)}`
                  : `查看与${draftLabel(previousRevision)}的差异`}
          </button>

          {diffOpen && (
            <div className="drc-diff-panel">
              {diffLoading ? (
                <p className="drc-muted">{isEn ? "Loading diff..." : "正在加载版本差异…"}</p>
              ) : diffError ? (
                <p role="alert" className="drc-error">
                  {diffError}
                </p>
              ) : activeDiff ? (
                <TextDiffView diff={activeDiff} />
              ) : (
                <p className="drc-muted">
                  {isEn ? "Diff unavailable." : "暂无法读取这两稿的文本差异。"}
                </p>
              )}
            </div>
          )}
        </div>
      )}

      {/* Collapsed superseded historical drafts stack */}
      {supersededRevisions.length > 0 && (
        <div className="drc-history-section">
          <button
            type="button"
            className="drc-history-toggle"
            aria-expanded={historyOpen}
            data-testid="drc-toggle-history"
            onClick={() => setHistoryOpen((prev) => !prev)}
          >
            {historyOpen
              ? isEn
                ? `Hide previous drafts (${supersededRevisions.length})`
                : `收起历史旧稿（${supersededRevisions.length} 稿）`
              : isEn
                ? `Previous superseded drafts (${supersededRevisions.length} collapsed)`
                : `历史旧稿（已折叠 ${supersededRevisions.length} 稿）`}
          </button>

          {historyOpen && (
            <ul className="drc-history-list" data-testid="drc-history-list">
              {supersededRevisions.map((oldRev) => {
                const isViewing = oldRev.revision_id === selected.revision_id;
                return (
                  <li
                    key={oldRev.revision_id}
                    className={`drc-history-item ${isViewing ? "is-viewing" : ""}`}
                    data-testid={`drc-history-item-${oldRev.revision_id}`}
                  >
                    <div className="drc-history-item-main">
                      <strong>{draftLabel(oldRev)}</strong>
                      <span className="drc-muted">
                        {isEn ? "Superseded" : "已替代"} · sha256:{shortHash(oldRev.sha256)}
                      </span>
                      {oldRev.delivered_at > 0 && (
                        <span className="drc-muted">{formatDate(oldRev.delivered_at, locale)}</span>
                      )}
                    </div>
                    <div className="drc-history-item-actions">
                      <button
                        type="button"
                        className="drc-link-btn"
                        onClick={() => selectRevision(isViewing ? stack.active_revision : oldRev)}
                      >
                        {isViewing
                          ? isEn
                            ? "Back to active"
                            : "返回当前稿"
                          : isEn
                            ? "Inspect draft"
                            : "查看此稿"}
                      </button>
                      {!readOnly && oldRev.revision_id !== stack.active_revision_id && (
                        <button
                          type="button"
                          className="drc-link-btn"
                          disabled={!canAct}
                          data-testid={`drc-rollback-btn-${oldRev.revision_id}`}
                          onClick={() => beginAction("rollback", oldRev)}
                        >
                          {isEn ? `Rollback to ${draftLabel(oldRev)}` : `回退至${draftLabel(oldRev)}`}
                        </button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}

      {/* Version-bound action bar strictly tied to the currently selected revision */}
      <footer className="drc-actions-bar" data-testid="drc-actions-bar">
        <div className="drc-target-binding">
          {isEn
            ? `Bound to ${draftLabel(selected)} · sha256:${shortHash(selected.sha256)}`
            : `操作绑定至：${draftLabel(selected)} · sha256:${shortHash(selected.sha256)}`}
        </div>
        <div className="drc-action-buttons">
          {onOpenRevision && (
            <button type="button" className="drc-link-btn" onClick={() => onOpenRevision(selected)}>
              {isEn ? "Open draft" : "查看原稿"}
            </button>
          )}
          {onOpenReview && (selected.review.review_task_id || selected.review.reviewer_session) && (
            <button type="button" className="drc-link-btn" onClick={() => onOpenReview(selected)}>
              {isEn ? "Open review" : "查看复核"}
            </button>
          )}
          {!readOnly && selected.revision_id === stack.active_revision_id && (
            <>
              <button
                type="button"
                className="drc-btn drc-btn--primary"
                disabled={!canAct || stack.stack_status === "accepted"}
                data-testid="drc-action-accept"
                onClick={() => beginAction("accept", selected)}
              >
                {isEn ? "Finalize this draft" : "定稿此版"}
              </button>
              <button
                type="button"
                className="drc-btn"
                disabled={!canAct}
                data-testid="drc-action-return"
                onClick={() => beginAction("return", selected)}
              >
                {isEn ? "Return for revision" : "退回修订"}
              </button>
              {previousRevision && (
                <button
                  type="button"
                  className="drc-btn"
                  disabled={!canAct}
                  data-testid="drc-action-rollback-prev"
                  onClick={() => beginAction("rollback", previousRevision)}
                >
                  {isEn ? "Rollback to previous" : "回退至上一稿"}
                </button>
              )}
            </>
          )}
          {!readOnly && selected.revision_id !== stack.active_revision_id && (
            <button
              type="button"
              className="drc-btn drc-btn--primary"
              disabled={!canAct}
              data-testid="drc-action-rollback-selected"
              onClick={() => beginAction("rollback", selected)}
            >
              {isEn ? `Rollback to ${draftLabel(selected)}` : `回退至${draftLabel(selected)}`}
            </button>
          )}
        </div>
      </footer>

      {/* Inline version-bound confirmation panel */}
      {pendingAction && (
        <div
          className="drc-confirm-panel"
          role="region"
          aria-label={isEn ? "Confirm version decision" : "确认按稿决定"}
          data-testid="drc-confirm-panel"
        >
          <p className="drc-confirm-summary">
            {pendingAction.action === "accept"
              ? isEn
                ? `Finalize ${stack.name} (${draftLabel(pendingAction.target)}, sha256:${shortHash(pendingAction.target.sha256)})?`
                : `确认将「${stack.name}」定稿为 ${draftLabel(pendingAction.target)}（sha256:${shortHash(pendingAction.target.sha256)}）？`
              : pendingAction.action === "rollback"
                ? isEn
                  ? `Roll back ${stack.name} to ${draftLabel(pendingAction.target)} (sha256:${shortHash(pendingAction.target.sha256)})? Newer drafts remain preserved in history.`
                  : `确认将「${stack.name}」回退至 ${draftLabel(pendingAction.target)}（sha256:${shortHash(pendingAction.target.sha256)}）？原最新稿会保留在历史栈中不删除。`
                : isEn
                  ? `Return ${stack.name} (${draftLabel(pendingAction.target)}) with revision instructions:`
                  : `退回「${stack.name}」${draftLabel(pendingAction.target)}并填写修订意见：`}
          </p>
          {(pendingAction.action === "return" || pendingAction.action === "rollback") && (
            <label className="drc-confirm-field">
              <span>
                {pendingAction.action === "return"
                  ? isEn
                    ? "Revision feedback (required)"
                    : "修订意见（必填）"
                  : isEn
                    ? "Rollback note (optional)"
                    : "回退说明（选填）"}
              </span>
              <textarea
                rows={2}
                value={feedback}
                disabled={saving}
                required={pendingAction.action === "return"}
                data-testid="drc-confirm-feedback"
                onChange={(e) => setFeedback(e.target.value)}
                placeholder={
                  pendingAction.action === "return"
                    ? isEn
                      ? "Describe what needs to be revised..."
                      : "写明这一稿需要修改的地方…"
                    : isEn
                      ? "Optional reason for rolling back..."
                      : "可选：说明为何回退至该旧稿…"
                }
              />
            </label>
          )}
          {actionError && (
            <p role="alert" className="drc-error">
              {actionError}
            </p>
          )}
          <div className="drc-confirm-actions">
            <button
              type="button"
              className="drc-btn"
              disabled={saving}
              onClick={() => {
                setPendingAction(null);
                setActionError("");
              }}
            >
              {isEn ? "Cancel" : "取消"}
            </button>
            <button
              type="button"
              className="drc-btn drc-btn--primary"
              disabled={saving || (pendingAction.action === "return" && !feedback.trim())}
              data-testid="drc-confirm-submit"
              onClick={() => void confirmPendingAction()}
            >
              {saving
                ? isEn
                  ? "Saving..."
                  : "正在保存…"
                : pendingAction.action === "accept"
                  ? isEn
                    ? "Confirm finalization"
                    : "确认定稿此版"
                  : pendingAction.action === "rollback"
                    ? isEn
                      ? "Confirm rollback"
                      : "确认回退至此稿"
                    : isEn
                      ? "Confirm return"
                      : "确认退回修订"}
            </button>
          </div>
        </div>
      )}
    </article>
  );
}
