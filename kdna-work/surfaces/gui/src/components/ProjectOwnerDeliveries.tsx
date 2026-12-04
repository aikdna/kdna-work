import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import {
  ASSISTANT_CONTEXT_CHANGED,
  PROJECTS_CHANGED,
  WALL_CHANGED,
  decideProjectOwnerDelivery,
  type ProjectArtifactRecord,
  type ProjectDeliveryVerdict,
  type ProjectDetail,
  type ProjectOwnerDelivery,
  type ProjectOwnerDeliveryDecision,
} from "../api";
import {
  extractReviewEvidenceChips,
  getDeliverableDiff,
  type DeliverableDecisionResult,
  type DeliverableDiff,
  type DeliverableStack,
  type ReviewEvidenceChip,
} from "../api/projectDeliverables";
import { usePanelDialog } from "../usePanelDialog";
import { DeliverableReviewCard } from "./DeliverableReviewCard";
import { Icon } from "./Icon";
import { TextDiffView } from "./TextDiffView";

export const ownerDeliveryKey = (row: ProjectOwnerDelivery) =>
  JSON.stringify([
    row.task_id,
    row.attempt,
    row.artifact_id,
    row.artifact_sha256,
    row.report_sha256,
  ]);

export const ownerDeliveryVersion = (
  row: ProjectOwnerDelivery,
): [string, { count: number }] =>
  row.revision_number > 0
    ? ["projectDelivery.revision", { count: row.revision_number }]
    : ["projectDelivery.original", { count: 1 }];

export const registeredOwnerArtifact = (data: ProjectDetail, row: ProjectOwnerDelivery) =>
  data.project.artifacts.find(record => record.id === row.artifact_id &&
    record.sha256 === row.artifact_sha256 && record.task_id === row.task_id &&
    record.source_session_id === row.attempt && record.produced_by === row.author_id);

type Props = {
  data: ProjectDetail;
  rows: ProjectOwnerDelivery[];
  deliverableStacks?: DeliverableStack[];
  readOnly?: boolean;
  loading?: boolean;
  home?: boolean;
  panel?: boolean;
  onTask: (id: string) => void;
  onArtifact: (record: ProjectArtifactRecord) => void;
  onDraft?: (row: ProjectOwnerDelivery) => void;
  onReview?: (row: ProjectOwnerDelivery) => void;
  onDecision: (
    projectId: string,
    row: ProjectOwnerDelivery,
    receipt: ProjectOwnerDeliveryDecision,
  ) => void;
  onDeliverableDecision?: (result: DeliverableDecisionResult) => void;
  onRevise?: (row: ProjectOwnerDelivery, trigger: HTMLButtonElement) => void;
};

function verificationBadgeTone(status: ProjectOwnerDelivery["review"]["status"]): string {
  if (status === "assessment_recorded" || status === "member_accepted") return "ok";
  if (status === "needs_work") return "danger";
  if (status === "unverified") return "warn";
  return "muted";
}

export function ProjectOwnerDeliveries({
  data,
  rows,
  deliverableStacks,
  readOnly,
  loading,
  home,
  panel = false,
  onTask,
  onArtifact,
  onDraft,
  onReview,
  onDecision,
  onDeliverableDecision,
  onRevise,
}: Props) {
  const { t, i18n } = useTranslation();
  const isEn = (i18n.resolvedLanguage || i18n.language || "zh").toLowerCase().startsWith("en");
  const [choice, setChoice] = useState<{
    row: ProjectOwnerDelivery;
    verdict: ProjectDeliveryVerdict;
  } | null>(null);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [supersededOpen, setSupersededOpen] = useState(false);
  const [inspectedChip, setInspectedChip] = useState<{
    rowKey: string;
    chip: ReviewEvidenceChip;
  } | null>(null);
  const [inlineDiffs, setInlineDiffs] = useState<
    Record<string, { open: boolean; loading: boolean; diff: DeliverableDiff | null; error: string }>
  >({});

  const id = useId();
  const dialog = useRef<HTMLDivElement>(null);
  const locked = useRef(false);
  const sequence = useRef(0);
  const canChoose =
    !readOnly && typeof data.assistant_managed === "boolean" && data.project.status === "active";
  const current = choice && rows.find((row) => ownerDeliveryKey(row) === ownerDeliveryKey(choice.row));
  const canOpenDraft = (row: ProjectOwnerDelivery) =>
    !!(registeredOwnerArtifact(data, row) || (data.assistant_managed && onDraft && row.draft?.path));
  const decisionsFor = (row: ProjectOwnerDelivery): ProjectDeliveryVerdict[] => {
    if (!canChoose || row.decision || !canOpenDraft(row)) return [];
    if (data.assistant_managed) return row.allowed_decisions || [];
    return row.status === "pending" ? ["accept", "return"] : [];
  };
  const stale =
    !!choice &&
    (!current ||
      current.review_token !== choice.row.review_token ||
      !decisionsFor(current).includes(choice.verdict));
  const close = () => {
    if (!locked.current) setChoice(null);
  };
  usePanelDialog(dialog, !!choice, id, close);
  useEffect(() => {
    const changed = () => {
      ++sequence.current;
      locked.current = false;
      setSaving(false);
      setChoice(null);
      setFeedback("");
      setError("");
    };
    window.addEventListener(ASSISTANT_CONTEXT_CHANGED, changed);
    window.addEventListener(WALL_CHANGED, changed);
    return () => {
      ++sequence.current;
      window.removeEventListener(ASSISTANT_CONTEXT_CHANGED, changed);
      window.removeEventListener(WALL_CHANGED, changed);
    };
  }, []);

  const displayVersion = (row: ProjectOwnerDelivery) => t(...ownerDeliveryVersion(row));
  const displayDate = (at: number) =>
    Number.isFinite(at) && at > 0
      ? new Date(at * 1000).toLocaleString(i18n.resolvedLanguage, {
          dateStyle: "medium",
          timeStyle: "short",
        })
      : "";
  const description = (row: ProjectOwnerDelivery) =>
    [
      displayVersion(row),
      row.author_name,
      displayDate(row.delivered_at),
      row.attempt_number > 1 ? t("projectDetail.attempt", { count: row.attempt_number }) : "",
    ]
      .filter(Boolean)
      .join(" · ");
  const review = (row: ProjectOwnerDelivery) =>
    [row.review.reviewer_name, t(`projectDelivery.check.${row.review.status}`)]
      .filter(Boolean)
      .join(" · ");

  const evidenceChipsFor = (row: ProjectOwnerDelivery): ReviewEvidenceChip[] => {
    const stackRev = deliverableStacks
      ?.flatMap((stack) => stack.revisions)
      .find((rev) => rev.revision_id === row.artifact_id && rev.attempt_id === row.attempt);
    if (stackRev?.review.evidence_catalog.length) return stackRev.review.evidence_catalog;
    const reviewTask = row.review.task_id
      ? data.project.tasks.find((task) => task.id === row.review.task_id)
      : data.project.tasks.find((task) => task.id === row.task_id);
    return extractReviewEvidenceChips(reviewTask?.review as Record<string, any> | undefined);
  };

  const stackMatchFor = (row: ProjectOwnerDelivery) => {
    if (!deliverableStacks?.length) return null;
    for (const stack of deliverableStacks) {
      const idx = stack.revisions.findIndex(
        (rev) => rev.revision_id === row.artifact_id && rev.attempt_id === row.attempt,
      );
      if (idx >= 0) return { stack, rev: stack.revisions[idx], prev: idx > 0 ? stack.revisions[idx - 1] : null };
    }
    return null;
  };

  const toggleRowDiff = async (row: ProjectOwnerDelivery) => {
    const key = ownerDeliveryKey(row);
    const existing = inlineDiffs[key];
    if (existing?.open) {
      setInlineDiffs((prev) => ({ ...prev, [key]: { ...existing, open: false } }));
      return;
    }
    const matched = stackMatchFor(row);
    if (!matched || !matched.prev) return;
    if (matched.rev.diff_from_previous?.available) {
      setInlineDiffs((prev) => ({
        ...prev,
        [key]: { open: true, loading: false, diff: matched.rev.diff_from_previous, error: "" },
      }));
      return;
    }
    setInlineDiffs((prev) => ({
      ...prev,
      [key]: { open: true, loading: true, diff: existing?.diff || null, error: "" },
    }));
    try {
      const diff = await getDeliverableDiff(data.project.id, matched.stack.deliverable_id, {
        from_revision_id: matched.prev.revision_id,
        to_revision_id: matched.rev.revision_id,
      });
      setInlineDiffs((prev) => ({ ...prev, [key]: { open: true, loading: false, diff, error: "" } }));
    } catch (err) {
      setInlineDiffs((prev) => ({
        ...prev,
        [key]: {
          open: true,
          loading: false,
          diff: null,
          error: err instanceof Error ? err.message : isEn ? "Failed to load diff" : "加载版本差异失败",
        },
      }));
    }
  };

  const show = (row: ProjectOwnerDelivery, verdict: ProjectDeliveryVerdict) => {
    setChoice({ row, verdict });
    setFeedback("");
    setError("");
  };
  const save = async () => {
    if (
      !choice ||
      stale ||
      loading ||
      locked.current ||
      (choice.verdict === "return" && !feedback.trim())
    )
      return;
    locked.current = true;
    setSaving(true);
    setError("");
    const request = ++sequence.current;
    try {
      const receipt = await decideProjectOwnerDelivery(
        data.project.id,
        choice.row,
        choice.verdict,
        feedback.trim(),
      );
      if (request !== sequence.current) return;
      onDecision(data.project.id, choice.row, receipt);
      setChoice(null);
      window.dispatchEvent(new Event(PROJECTS_CHANGED));
    } catch (reason) {
      if (request !== sequence.current) return;
      const code = reason instanceof Error ? reason.message : "";
      const key =
        code === "project_owner_delivery_changed" ||
        code === "project_owner_delivery_already_decided"
          ? "changed"
          : code === "project_owner_delivery_snapshot_changed"
            ? "snapshotChanged"
            : "failed";
      setError(t(`projectDelivery.${key}`));
    } finally {
      if (request === sequence.current) {
        locked.current = false;
        setSaving(false);
      }
    }
  };

  // If full deliverable stacks are explicitly provided without raw owner_deliveries rows,
  // render the rich DeliverableReviewCard stack list directly.
  if (!rows.length && deliverableStacks?.length) {
    const Header = home ? "h2" : "h3";
    return (
      <section className="project-owner-deliveries" aria-labelledby={`${id}-heading`}>
        <Header id={`${id}-heading`}>{t("projectDelivery.title")}</Header>
        <div className="project-deliverable-stack-list" data-testid="deliverable-stack-list">
          {deliverableStacks.map((stack) => (
            <DeliverableReviewCard
              key={stack.deliverable_id}
              projectId={data.project.id}
              stack={stack}
              readOnly={readOnly}
              busy={loading}
              onDecisionRecorded={onDeliverableDecision}
            />
          ))}
        </div>
      </section>
    );
  }

  if (!rows.length) return null;

  // Fold superseded / historical intermediate records away from the active owner decision queue.
  const activeRows = rows.filter((row) => row.status !== "superseded" && row.status !== "recorded");
  const supersededRows = rows.filter((row) => row.status === "superseded" || row.status === "recorded");
  const action = choice?.verdict === "accept" ? "confirmAccept" : "confirmReturn";
  const Header = home ? "h2" : "h3";

  const renderRow = (row: ProjectOwnerDelivery) => {
    const rowKey = ownerDeliveryKey(row);
    const artifact = registeredOwnerArtifact(data, row);
    const task = data.project.tasks.find((item) => item.id === row.task_id);
    const isCurrent = (task?.source_attempt || task?.report?.evidence?.session_id) === row.attempt;
    const decisions = decisionsFor(row);
    const tone = verificationBadgeTone(row.review.status);
    const chips = evidenceChipsFor(row);
    const matchedStack = stackMatchFor(row);
    const diffState = inlineDiffs[rowKey];

    const evidence = <>
      {chips.length > 0 && (
        <span className="project-delivery-chip-group" data-testid={`delivery-evidence-chips-${row.artifact_id}`}>
          {chips.map((chip) => {
            const selected = inspectedChip?.rowKey === rowKey && inspectedChip.chip.short_id === chip.short_id;
            const label = isEn ? chip.summary_en : chip.summary_zh;
            return <button key={chip.short_id} type="button"
              className={`project-delivery-evidence-chip ${selected ? "is-selected" : ""}`}
              aria-pressed={selected} title={label} onClick={() => setInspectedChip(selected ? null : { rowKey, chip })}>
              <span>{chip.short_id}</span>{panel && label && <span>{label}</span>}
            </button>;
          })}
        </span>
      )}
      {inspectedChip?.rowKey === rowKey && (
        <div className="project-delivery-chip-detail" data-testid={`delivery-evidence-detail-${row.artifact_id}`}>
          <strong>{inspectedChip.chip.short_id} · {isEn ? inspectedChip.chip.summary_en : inspectedChip.chip.summary_zh}</strong>
          <div className="project-detail-muted">
            {inspectedChip.chip.tool_name}
            {inspectedChip.chip.target_path ? ` · ${inspectedChip.chip.target_path}` : ""}
            {inspectedChip.chip.sha256 ? ` · sha256:${inspectedChip.chip.sha256.slice(0, 16)}` : ""}
          </div>
        </div>
      )}
    </>;

    return (
      <li
        key={rowKey}
        className={`project-owner-delivery-row ${row.status === "superseded" ? "project-owner-delivery-row--superseded" : ""}`}
        data-testid={`owner-delivery-${row.artifact_id}`} data-state={row.status}
      >
        <div className="project-owner-delivery-heading">
          <strong>{row.name}</strong>
          <span className={panel ? "project-draft-status" : "project-detail-muted"} aria-live="polite">
            {t(`projectDelivery.status.${row.status}`)}
          </span>
          {!panel && row.status === "pending" && (
            <span className="project-delivery-latest-pill">
              {isEn ? "Latest active" : "当前最新稿"}
            </span>
          )}
        </div>
        <p className="project-detail-muted project-draft-meta">
          {description(row)}
          {!panel && row.artifact_sha256 ? ` · sha256:${row.artifact_sha256.slice(0, 8)}` : ""}
        </p>
        <div className="project-owner-delivery-review-row">
          <span className={`project-delivery-verify-pill project-delivery-tone--${tone}`}>
            {review(row)}
          </span>
          {!panel && evidence}
        </div>
        {decisions.includes("return") &&
          !decisions.includes("accept") &&
          row.review.status === "unverified" && (
            <p className="project-detail-muted">{t("projectDelivery.returnUnverified")}</p>
          )}
        {row.decision && (
          <p className="project-detail-muted">
            {t("projectDelivery.decidedAt", { date: displayDate(row.decision.at) })}
          </p>
        )}
        {row.decision?.feedback && <p className="project-long-text">{row.decision.feedback}</p>}
        <div className="project-owner-delivery-actions">
          {canOpenDraft(row) && (
            <button
              type="button"
              className="project-text-action project-draft-open"
              onClick={() => {
                if (artifact) onArtifact(artifact);
                else onDraft?.(row);
              }}
            >
              {t("projectDelivery.openDraft")}
            </button>
          )}
          {home && (
            <button
              type="button"
              className="project-text-action"
              onClick={() => onTask(row.task_id)}
            >
              {t("projectDelivery.openTask")}
            </button>
          )}
          {(row.review.task_id || (row.review.reviewer_session && onReview)) && (
            <button
              type="button"
              className="project-text-action"
              onClick={() => {
                if (row.review.reviewer_session && onReview) onReview(row);
                else if (row.review.task_id) onTask(row.review.task_id);
              }}
            >
              {t("projectDelivery.openReview")}
            </button>
          )}
          {matchedStack?.prev && (
            <button
              type="button"
              className="project-text-action"
              aria-expanded={Boolean(diffState?.open)}
              onClick={() => void toggleRowDiff(row)}
            >
              {diffState?.open
                ? isEn
                  ? "Hide diff"
                  : "收起差异"
                : isEn
                  ? "Compare previous"
                  : "对比上一稿"}
            </button>
          )}
          {decisions.includes("accept") && (
            <button
              type="button"
              className="project-text-action"
              disabled={loading}
              onClick={() => show(row, "accept")}
            >
              {t("projectDelivery.accept")}
            </button>
          )}
          {decisions.includes("return") && (
            <button
              type="button"
              className="project-text-action"
              disabled={loading}
              onClick={() => show(row, "return")}
            >
              {t("projectDelivery.return")}
            </button>
          )}
          {canChoose &&
            onRevise &&
            isCurrent &&
            row.status === "returned" &&
            row.decision?.feedback && (
              <button
                type="button"
                className="project-text-action"
                disabled={loading}
                onClick={(event) => onRevise(row, event.currentTarget)}
              >
                {t("projectDelivery.reviseFromFeedback")}
              </button>
            )}
        </div>
        {panel && (chips.length > 0 || row.artifact_sha256) && <details className="project-draft-evidence">
          <summary><Icon name="chevronRight" size={14}/>{chips.length > 0
            ? t("projectDelivery.evidence", { count: chips.length }) : t("projectDetail.followupVersion")}</summary>
          {evidence}
          {row.artifact_sha256 && <p className="project-detail-muted project-draft-meta">
            {t("projectDetail.followupFileHash")} <code>{row.artifact_sha256}</code>
          </p>}
        </details>}
        {diffState?.open && (
          <div className="project-delivery-inline-diff">
            {diffState.loading ? (
              <p className="project-detail-muted">{isEn ? "Loading diff..." : "正在加载版本差异…"}</p>
            ) : diffState.error ? (
              <p role="alert" className="project-detail-error">
                {diffState.error}
              </p>
            ) : diffState.diff ? (
              <TextDiffView diff={diffState.diff} />
            ) : null}
          </div>
        )}
      </li>
    );
  };

  return (
    <section className="project-owner-deliveries" aria-labelledby={`${id}-heading`}>
      <Header id={`${id}-heading`}>{t("projectDelivery.title")}</Header>
      {activeRows.length > 0 && (
        <ul className="project-owner-delivery-list" data-testid="owner-deliveries-active-list">
          {activeRows.map(renderRow)}
        </ul>
      )}
      {supersededRows.length > 0 && (
        <div className="project-owner-delivery-superseded">
          <button
            type="button"
            className="project-text-action project-owner-delivery-superseded-toggle"
            aria-expanded={supersededOpen}
            data-testid="owner-deliveries-superseded-toggle"
            onClick={() => setSupersededOpen((open) => !open)}
          >
            {panel ? <><Icon name="chevronRight" size={14}/>{t("projectDelivery.pastDrafts", { count: supersededRows.length })}</> : supersededOpen
              ? isEn
                ? `Hide previous drafts (${supersededRows.length})`
                : `收起历史旧稿（${supersededRows.length} 份）`
              : isEn
                ? `Previous drafts (${supersededRows.length} superseded collapsed)`
                : `历史旧稿（已折叠 ${supersededRows.length} 份被替代稿件）`}
          </button>
          {supersededOpen && (
            <ul
              className="project-owner-delivery-list project-owner-delivery-list--superseded"
              data-testid="owner-deliveries-superseded-list"
            >
              {supersededRows.map(renderRow)}
            </ul>
          )}
        </div>
      )}
      {choice &&
        createPortal(
          <div
            ref={dialog}
            tabIndex={-1}
            className="promote-backdrop"
            role="dialog"
            aria-modal="true"
            aria-labelledby={`${id}-title`}
            aria-describedby={`${id}-target`}
          >
            <div className="promote-card project-followup-card">
              <h3 id={`${id}-title`}>{t(`projectDelivery.${action}`)}</h3>
              <div className="project-followup-body">
                <div id={`${id}-target`}>
                  <strong>{choice.row.name}</strong>
                  <p>{description(choice.row)}</p>
                  <p>{review(choice.row)}</p>
                </div>
                {choice.verdict === "return" && (
                  <label className="project-owner-delivery-feedback" htmlFor={`${id}-feedback`}>
                    {t("projectDelivery.feedback")}
                    <textarea
                      id={`${id}-feedback`}
                      rows={3}
                      maxLength={12000}
                      required
                      value={feedback}
                      disabled={saving}
                      onChange={(event) => setFeedback(event.target.value)}
                    />
                  </label>
                )}
                {(error || stale) && (
                  <p role="alert" className="project-detail-error">
                    {error || t("projectDelivery.changed")}
                  </p>
                )}
              </div>
              <div className="promote-actions">
                <button
                  type="button"
                  className="project-text-action"
                  disabled={saving}
                  onClick={close}
                >
                  {t("common.cancel")}
                </button>
                <button
                  type="button"
                  className="project-text-action"
                  aria-busy={saving}
                  disabled={
                    saving ||
                    loading ||
                    stale ||
                    (choice.verdict === "return" && !feedback.trim())
                  }
                  onClick={() => void save()}
                >
                  {t(`projectDelivery.${action}`)}
                </button>
              </div>
            </div>
          </div>,
          document.body,
        )}
    </section>
  );
}
