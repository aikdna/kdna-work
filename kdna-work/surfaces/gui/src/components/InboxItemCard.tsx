import { useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { continueProject } from "../api";
import { BoundedWorkControl } from "./BoundedWorkControl";
import { useTranslation } from "react-i18next";
import type { InboxItem } from "../api";
import type { QuestionOption } from "../types";
import { groupedAnswers } from "../questionAnswers";
import { humanizeApprovalTitle } from "../humanize";
import { ArtifactOpenContext, Markdown, OPEN_ARTIFACT_EVENT } from "./Markdown";
import {
  ApprovalCard,
  approvalActionLabels,
  approvalScopeLabels,
  PreviewBlock,
  ProvenanceList,
  ReviewHesitation,
  SaveSkillPreview,
  scopeNote,
  TitleText,
  FileChangePreview,
  isFileWrite,
  isProjectAction,
  isPlannedJudgmentRequest,
  type PlannedJudgmentTarget,
} from "./ApprovalCard";

// One Inbox item, rendered identically in the Inbox list and inline in its own session view
// (answer-in-context). Resolving either place hits the same item id — first responder wins.
// Questions (ask_user) mirror Claude Code's AskUserQuestion: optional quick-reply options + an
// always-available free-text escape, with optional multi-select. Rich options
// ({label, description, recommended, preview}) and grouped questions (a stepper) are borrowed
// from upstream OPE-51 — plain-string options and single questions render exactly as before.

// Shared styles (mock parity — same language as SourcesDrawer/PersonaView).
const SEC = "text-[11px] uppercase tracking-[0.05em] text-faint font-semibold";
const BTN_PRIMARY =
  "px-3 py-1.5 rounded-lg bg-accent text-white text-[12.5px] font-medium hover:brightness-105 disabled:opacity-40 disabled:hover:brightness-100";
const BTN_BORDERED =
  "px-3 py-1.5 rounded-lg border border-line bg-paper text-[12.5px] hover:border-lineStrong";
// §35 approval buttons: blue border for the primary, quiet Deny (matches ApprovalCard).
const BTN_ACCENT =
  "px-3 py-1.5 rounded-lg border border-accent text-accent text-[12.5px] font-semibold hover:bg-accentSoft";
const BTN_QUIET = "px-3 py-1.5 text-[12.5px] text-faint hover:text-danger";
const OPT_BASE =
  "inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full border text-[13px] transition-colors";
const OPT_OFF = "border-line bg-paper text-ink hover:border-accent hover:bg-accentSoft/50";
const OPT_ON = "border-accent bg-accentSoft text-accent font-medium";
const INPUT =
  "flex-1 min-w-0 rounded-lg bg-paper border border-line px-3 py-2 text-[13px] text-ink placeholder:text-faint outline-none focus:border-lineStrong";
// Rich options stack as full-width rows (pills can't hold a description line).
const ROW_BASE = "w-full text-left rounded-lg border px-3 py-1.5 transition-colors";
const ROW_OFF = "border-line bg-paper hover:border-accent hover:bg-accentSoft/50";
const ROW_ON = "border-accent bg-accentSoft";

// -- question normalization ---------------------------------------------------

interface NormOption {
  label: string;
  description: string;
  recommended: boolean;
  preview: string;
}

const normOption = (o: QuestionOption): NormOption =>
  typeof o === "string"
    ? { label: o, description: "", recommended: false, preview: "" }
    : {
        label: o.label || "",
        description: o.description || "",
        recommended: !!o.recommended,
        preview: o.preview || "",
      };

interface QSpec {
  question: string;
  header: string;
  options: NormOption[];
  allowText: boolean;
  multi: boolean;
}

type QuestionAnswer = { text?: string; options?: string[] };

function answerText(answer?: QuestionAnswer): string | undefined {
  return answer && [...(answer.options ?? []), answer.text].filter(Boolean).join(", ");
}

// The item's question steps: the grouped `questions` list, or the singular fields as one step.
function specsFor(item: InboxItem): QSpec[] {
  const grouped = item.questions || [];
  if (grouped.length)
    return grouped.map((q) => ({
      question: q.question,
      header: q.header || "",
      options: (q.options || []).map(normOption),
      allowText: q.allow_text !== false,
      multi: !!q.multi,
    }));
  return [
    {
      question: item.title,
      header: item.header || "",
      options: (item.options || []).map(normOption),
      allowText: item.allow_text !== false,
      multi: !!item.multi,
    },
  ];
}

// -- one question (options + free-text escape) --------------------------------

function QuestionBlock({
  spec,
  onAnswer,
  recommendedTag,
  initialAnswer,
  grouped = false,
  isLast = true,
  busy = false,
  onSkip,
}: {
  spec: QSpec;
  onAnswer: (answer: QuestionAnswer) => void;
  recommendedTag: ReactNode;
  initialAnswer?: QuestionAnswer;
  grouped?: boolean;
  isLast?: boolean;
  busy?: boolean;
  onSkip?: () => void;
}) {
  const { t } = useTranslation();
  const [selected, setSelected] = useState<string[]>(initialAnswer?.options ?? []);
  const [text, setText] = useState(initialAnswer?.text ?? "");
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const { options, multi } = spec;
  const acceptsText = spec.allowText || options.length === 0;
  const answer = { options: multi ? selected : undefined, text: acceptsText ? text.trim() : undefined };
  const canContinue = !!(answer.text || answer.options?.length);
  // Any description/preview upgrades pills to stacked rows; any preview adds the side pane.
  const rich = options.some((o) => o.description || o.preview);
  const hasPreview = options.some((o) => o.preview);

  const pick = (o: NormOption) => {
    if (multi)
      setSelected((s) => (s.includes(o.label) ? s.filter((x) => x !== o.label) : [...s, o.label]));
    else onAnswer({ options: [o.label] });
  };

  const multiSubmitLabel = grouped
    ? isLast
      ? selected.length
        ? t("inbox.cardSendAnswersCount", { count: selected.length })
        : t("inbox.cardSendAnswers")
      : selected.length
        ? t("inbox.cardNextQuestionCount", { count: selected.length })
        : t("inbox.cardNextQuestion")
    : selected.length
      ? t("inbox.cardSendCount", { count: selected.length })
      : t("inbox.cardSend");

  const textSubmitLabel = grouped
    ? isLast
      ? t("inbox.cardSendAnswers")
      : t("inbox.cardNextQuestion")
    : t("inbox.cardSend");

  // The pane follows hover/focus, falls back to the selected option, then the first preview.
  const selIdx = options.findIndex((o) => selected.includes(o.label));
  const previewIdx =
    hoverIdx ?? (selIdx >= 0 && options[selIdx].preview ? selIdx : options.findIndex((o) => o.preview));
  const preview = previewIdx >= 0 ? options[previewIdx].preview : "";

  const checkbox = (on: boolean) => (
    <span
      aria-hidden="true"
      className={
        "w-4 h-4 rounded border inline-flex items-center justify-center shrink-0 text-micro leading-none " +
        (on ? "border-accent bg-accent text-white" : "border-lineStrong bg-panel")
      }
    >
      {on ? "✓" : ""}
    </span>
  );

  const optionRows = (
    <div className={hasPreview ? "flex flex-col gap-1.5 min-w-0 sm:w-[46%] shrink-0" : "flex flex-col gap-1.5 mt-2"}>
      {options.map((o, i) => {
        const on = selected.includes(o.label);
        return (
          <button
            type="button"
            key={o.label + i}
            className={ROW_BASE + " " + (on ? ROW_ON : ROW_OFF)}
            aria-pressed={multi || initialAnswer ? on : undefined}
            onMouseEnter={() => setHoverIdx(i)}
            onMouseLeave={() => setHoverIdx(null)}
            onFocus={() => setHoverIdx(i)}
            onBlur={() => setHoverIdx(null)}
            onClick={() => pick(o)}
          >
            <span
              className={
                "flex items-center gap-2 text-body " + (on ? "text-accent font-medium" : "text-ink font-medium")
              }
            >
              {multi && checkbox(on)}
              <span className="min-w-0 truncate">{o.label}</span>
              {o.recommended && recommendedTag}
            </span>
            {o.description && (
              <span className={"block text-caption text-muted mt-0.5 leading-snug" + (multi ? " pl-6" : "")}>
                {o.description}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );

  const onTextKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" && !e.nativeEvent.isComposing && canContinue) {
      e.preventDefault();
      onAnswer(answer);
    }
  };

  return (
    <div>
      {options.length > 0 &&
        (hasPreview ? (
          // Two-pane: options left, preview right; stacks vertically on narrow widths.
          <div className="flex flex-col sm:flex-row gap-3 mt-2.5">
            {optionRows}
            <pre
              data-testid="question-preview"
              className="flex-1 min-w-0 rounded-lg border border-line bg-paper p-3 text-caption leading-relaxed font-mono whitespace-pre overflow-auto max-h-72 text-ink"
            >
              {preview}
            </pre>
          </div>
        ) : rich ? (
          optionRows
        ) : (
          // Plain-string options: pills, with clear checkbox affordance when multi-select.
          <div className="flex flex-wrap gap-2 mt-2.5">
            {options.map((o) => {
              const on = selected.includes(o.label);
              return (
                <button
                  type="button"
                  key={o.label}
                  className={OPT_BASE + " " + (on ? OPT_ON : OPT_OFF)}
                  aria-pressed={multi || initialAnswer ? on : undefined}
                  onClick={() => pick(o)}
                >
                  {multi && checkbox(on)}
                  {o.label}
                </button>
              );
            })}
          </div>
        ))}
      {multi ? (
        <>
          {acceptsText && (
            <input
              className={INPUT + " w-full mt-2"}
              aria-label={spec.question}
              placeholder={options.length ? t("inbox.cardAnswerSupplement") : t("inbox.cardAnswerPlaceholder")}
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={onTextKeyDown}
            />
          )}
          <div className="response-actions flex flex-wrap items-center justify-between gap-2 mt-2.5 pt-2.5 pb-3 -mb-3.5 border-t border-line bg-panel">
            {grouped && onSkip ? (
              <button type="button" className={BTN_BORDERED} onClick={onSkip}>
                {t("inbox.cardSkipQuestion")}
              </button>
            ) : (
              <span />
            )}
            <button
              type="button"
              data-testid="question-submit"
              className={BTN_PRIMARY + " inline-flex items-center gap-1.5 shrink-0"}
              disabled={!canContinue}
              aria-busy={(busy && isLast) || undefined}
              onClick={() => onAnswer(answer)}
            >
              {busy && isLast && <span className="spinner" aria-hidden="true" />}
              {multiSubmitLabel}
            </button>
          </div>
        </>
      ) : (
        <>
          {acceptsText && (
            <div className="flex flex-wrap items-center gap-2 mt-2.5">
              <input
                className={INPUT}
                aria-label={spec.question}
                placeholder={options.length ? t("inbox.cardAnswerOwn") : t("inbox.cardAnswerPlaceholder")}
                value={text}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={onTextKeyDown}
              />
              <button
                type="button"
                data-testid="question-submit"
                className={BTN_PRIMARY + " inline-flex items-center gap-1.5 shrink-0"}
                disabled={!canContinue}
                aria-busy={(busy && isLast) || undefined}
                onClick={() => onAnswer(answer)}
              >
                {busy && isLast && <span className="spinner" aria-hidden="true" />}
                {textSubmitLabel}
              </button>
            </div>
          )}
          {grouped && onSkip && (
            <div className="mt-2">
              <button type="button" className={BTN_BORDERED + " question-skip"} onClick={onSkip}>
                {t("inbox.cardSkipQuestion")}
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// -- the question card (single, or grouped as a stepper) ----------------------

function QuestionCard({
  item,
  onResolve,
  chip,
  submitting,
}: {
  item: InboxItem;
  onResolve: (id: string, resolution: string) => unknown;
  chip?: ReactNode;
  submitting?: boolean;
}) {
  const { t } = useTranslation();
  const specs = specsFor(item);
  const grouped = (item.questions?.length ?? 0) > 0;
  const [step, setStep] = useState(0);
  const [answers, setAnswers] = useState<Record<number, QuestionAnswer | undefined>>({});
  const [sending, setSending] = useState(false);
  const [failed, setFailed] = useState(false);
  const sendingRef = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const moveFocus = useRef(false);
  const spec = specs[Math.min(step, specs.length - 1)];
  const isLast = !grouped || step + 1 === specs.length;
  const busy = sending || submitting;
  useEffect(() => {
    if (!moveFocus.current) return;
    moveFocus.current = false;
    heading.current?.focus();
  }, [step]);

  const send = async (resolution: string) => {
    if (submitting || sendingRef.current) return;
    sendingRef.current = true;
    setSending(true);
    setFailed(false);
    try {
      await onResolve(item.id, resolution);
    } catch {
      setFailed(true);
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };
  const save = (answer?: QuestionAnswer) => {
    if (!grouped) {
      void send(answerText(answer) || "");
      return;
    }
    const nextAnswers = { ...answers, [step]: answer };
    setAnswers(nextAnswers);
    if (step + 1 === specs.length) {
      const entries = specs.flatMap((question, index) => {
        const value = answerText(nextAnswers[index]);
        return value ? [[question.header || question.question, value]] : [];
      });
      void send(JSON.stringify(Object.fromEntries(entries)));
    } else {
      moveFocus.current = true;
      setStep(step + 1);
    }
  };

  const recommendedTag = (
    <span className="text-micro uppercase tracking-[0.04em] font-semibold text-ok bg-okSoft border border-okLine rounded-full px-1.5 py-px shrink-0">
      {t("inbox.cardRecommended")}
    </span>
  );

  return (
    <>
      <div className={SEC + " flex items-center gap-1.5"} data-testid={grouped ? "question-stepper" : undefined}>
        {grouped && step > 0 && (
          <button
            type="button"
            className="question-step-back text-faint hover:text-ink leading-none text-caption"
            title={t("inbox.cardPrevQuestion")}
            aria-label={t("inbox.cardPrevQuestion")}
            onClick={() => {
              moveFocus.current = true;
              setStep(step - 1);
            }}
          >
            ‹
          </button>
        )}
        <span className={grouped ? "text-accent" : undefined}>
          {spec.header || (grouped ? t("inbox.cardQuestionN", { n: step + 1 }) : t("inbox.cardQuestion"))}
        </span>
        {grouped && (
          <>
            <span>·</span>
            <span>{t("inbox.cardStepOf", { n: step + 1, total: specs.length })}</span>
          </>
        )}
        {spec.multi && (
          <>
            <span>·</span>
            <span>{t("inbox.cardMultiSelect")}</span>
          </>
        )}
      </div>
      <h3 className="text-[15px] font-semibold mt-0.5 leading-snug" ref={heading} tabIndex={-1}>{spec.question}</h3>
      {item.body ? (
        <div className="text-[13px] text-muted mt-1 whitespace-pre-wrap">{item.body}</div>
      ) : null}
      {chip}
      <fieldset disabled={busy} className="question-fieldset">
        <QuestionBlock
          key={step}
          spec={spec}
          onAnswer={save}
          initialAnswer={answers[step]}
          recommendedTag={recommendedTag}
          grouped={grouped}
          isLast={isLast}
          busy={busy}
          onSkip={grouped ? () => save() : undefined}
        />
      </fieldset>
      {failed && <p role="alert">{t("inbox.cardAnswerFailed")}</p>}
    </>
  );
}

// R3: a resolved card used to print the raw answer token — the very string the button posted —
// so an approved delegation read "已记录：allow". The label shown is the SAME copy the
// button the user pressed carried; anything that is not one of those tokens (a typed answer, or a
// header/question map) stays verbatim, so nothing is invented and nothing is hidden.
function resolutionLabel(t: (k: string, o?: Record<string, unknown>) => string, item: InboxItem): string {
  const raw = String(item.resolution || "");
  if (item.resolved_via === "task-stop") return t("tasks.stoppedPrompt");
  if (item.kind === "question" && item.questions?.length) {
    const answers = groupedAnswers(item.questions, raw);
    if (answers) return answers.map(({ question, answer }) => `${question} · ${answer || t("inbox.cardSkipped")}`).join("\n");
  }
  const tool = item.data?.tool;
  if (item.kind === "approval") {
    if (raw === "allow") return tool ? approvalActionLabels(tool).allow : t("inbox.cardApprove");
    if (raw === "deny") return tool ? approvalActionLabels(tool).deny : t("inbox.cardDeny");
    if (raw === "project_scope") return approvalScopeLabels().scope;
    if (raw === "allow_public_web_turn") return t("approval.allowPublicWebTurn");
    if (raw === "always_task") return t("inbox.cardAllowEveryTime");
  }
  if (item.kind === "directory" || item.kind === "plan") {
    try {
      const answer = JSON.parse(raw) as Record<string, unknown> | null;
      if (item.kind === "directory" && answer && typeof answer === "object" && "granted" in answer)
        return answer.granted ? t("inbox.cardGrant") : t("inbox.cardDeny");
      if (item.kind === "plan" && answer && typeof answer === "object" && "approved" in answer)
        return answer.approved ? t("inbox.cardApprove") : t("inbox.cardReject");
    } catch { /* not a JSON answer — fall through verbatim */ }
  }
  if (item.kind === "notification" && raw === "seen") return t("common.dismiss");
  return raw;
}

export function InboxItemCard({
  item,
  onResolve,
  chip,
  compact, readOnly, onChooseJudgment,
  submitting,
}: {
  item: InboxItem;
  onResolve: (id: string, resolution: string) => void;
  chip?: ReactNode; // optional "go to session" affordance (shown in the Inbox list, not inline)
  compact?: boolean; readOnly?: boolean;
  submitting?: boolean;
  onChooseJudgment?: (target: PlannedJudgmentTarget) => void;
}) {
  const { t } = useTranslation();
  const openInContext = useContext(ArtifactOpenContext);
  // WF-29 (Owner 口径：失败重载后仍可见): the refusal the server put on this notice is the initial
  // value, so a reload still shows why the last click did not go through; the click path
  // (`props_continue`) keeps overriding it for the current attempt.
  const [note, setNote] = useState<string>(() => String(item.data?.last_refusal?.text || ""));
  const isQuestion = item.kind === "question";
  const isPlan = item.kind === "plan";
  const title = isPlan && (!item.title || item.title === "Approve the plan?")
    ? t("inbox.planTitle") : item.title;
  const body = item.body && (isPlan
    ? <div className="plan-card"><div className="plan-body"><Markdown text={item.body}
        onOpenArtifact={openInContext || ((path) => window.dispatchEvent(new CustomEvent(OPEN_ARTIFACT_EVENT, {
          detail: { path, sessionId: item.session_id },
        })))} /></div></div>
    : <p className="text-body whitespace-pre-wrap">{item.body}</p>);
  const taskResult = item.session_navigation === "task" && item.kind === "notification";
  if (readOnly || item.state === "resolved" || taskResult) return <div className="mb-2.5 rounded-tokcard border border-line bg-panel px-3.5 py-3">
    <p role="status" className="text-caption text-muted">{t(readOnly ? "inbox.itemUnavailable" : taskResult ? "inbox.taskResultReadOnly" : "inbox.resolvedReadOnly")}</p>
    <h3 className="text-body mt-2">{title}</h3>{body}
    {item.resolution && <p className="text-caption text-muted whitespace-pre-wrap">{t("inbox.recordedAnswer", { answer: resolutionLabel(t, item) })}</p>}{chip}
  </div>;
  if (item.kind === "approval" && item.data?.tool && (
    isPlannedJudgmentRequest(item.data.tool, item.data.reason) || isProjectAction(item.data.tool)
    || item.data.tool === "web_search" || item.data.tool === "web_fetch" || item.data.tool === "research"
    || item.data.reconfirmation === "external_source"
  )) {
    return <>
      <ApprovalCard item={{
        kind: "approval",
        name: item.data.tool,
        args: item.data.arguments,
        reason: item.data.reason,
        category: item.data.category,
        plannedJudgment: item.data.planned_judgment,
        review: item.data.review,
        provenance: item.data.provenance,
        reconfirmation: item.data.reconfirmation === "external_source",
        externalSources: Array.isArray(item.data.external_sources) ? item.data.external_sources : undefined,
        prompt: { prompt_id: item.id, prompt_kind: "approval", session_id: item.session_id },
      }} onApprove={decision => onResolve(item.id, decision)} onChooseJudgment={onChooseJudgment} compact={compact} />
      {chip}
    </>;
  }
  return (
    <div
      className={"inbox-item-card " + (isQuestion ? "inbox-question-card " : "") + (
        compact
          ? "max-w-3xl mx-auto mb-2.5 rounded-tokcard border border-lineStrong bg-panel px-4 py-3.5 shadow-[0_8px_24px_rgba(0,0,0,0.08)]"
          : "mb-2.5 rounded-tokcard border border-line bg-panel px-3.5 py-3"
      )}
    >
      {/* §35: parked approvals wear the SAME humanized dress as the live card — one
          decision, one dialect. Items carry tool+arguments in data since 2026-07-14;
          older rows fall back to the raw kind/title/body treatment below. */}
      {item.kind === "approval" && item.data?.tool ? (
        <div className="flex items-center justify-between gap-3">
          <TitleText line={humanizeApprovalTitle(item.data.tool, item.data.arguments)} />
          {(() => {
            const s = scopeNote(item.data.tool, item.data.arguments);
            // **F-21（2026-09-27 第 43 回合）**：这一格和审批卡 `.approval-scope` 是**同一句话**
            // （都来自 `scopeNote().text`：「仅在本机执行」／「将离开本机 → …」）⇒ **同一档**
            // （caption 12）。它原来是写死的 `text-[11px]`，与另一处（`var(--text-caption)`）**两档**。
            return (
              <span className={"text-caption whitespace-nowrap pt-0.5 " + (s.external ? "text-warnInk" : "text-faint")}>
                {s.text}
              </span>
            );
          })()}
        </div>
      ) : isQuestion || item.kind === "directory" ? null : ( // QuestionCard owns its header + title
        // (stepper needs them); the folder request owns its own localized head below (WF-23).
        <>
          <div className={SEC}>{isPlan ? t("inbox.planKind") : t(`roster.kind.${item.kind}`, {defaultValue:item.kind})}</div>
          <div className="text-[15px] font-semibold mt-0.5 leading-snug">{title}</div>
        </>
      )}
      {item.kind === "approval" && item.data?.tool === "save_skill" ? (
        // Parked skill proposals wear the same review surface as the live card (§5.2).
        <SaveSkillPreview args={item.data.arguments} />
      ) : item.kind === "approval" && item.data?.tool && isFileWrite(item.data.tool) ? (
        <FileChangePreview name={item.data.tool} args={item.data.arguments}/>
      ) : item.kind === "approval" && item.data?.tool && typeof item.data.arguments?.command === "string" ? (
        <PreviewBlock text={item.data.arguments.command} />
      ) : isPlan ? body : !isQuestion && item.kind !== "directory" && item.body ? (
        <div className="text-[13px] text-muted mt-1 whitespace-pre-wrap">{item.body}</div>
      ) : null}
      {/* 阶段 15B 交付 2c/2b — a parked approval answers the same two questions the live card
          does: why the reviewer hesitated, and whose artifact this is. Same shared components,
          so the two cards cannot drift. */}
      {item.kind === "approval" && item.data?.tool ? (
        <>
          <ReviewHesitation note={item.data.review} />
          <ProvenanceList entries={item.data.provenance} />
        </>
      ) : null}
      {!isQuestion && chip}
      {item.kind === "approval" && <BoundedWorkControl sessionId={item.session_id} promptId={item.id} />}
      {item.kind === "notification" && item.data?.action === "continue_project" ? (
        <div className="response-actions mt-2.5">
          <button
            className={BTN_PRIMARY}
            data-testid="continue-project"
            onClick={() => void props_continue(item, setNote)}
          >
            {t("inbox.continueProject")}
          </button>
          {note && <p role="status" className="text-caption text-warnInk mt-1.5 whitespace-pre-wrap">{note}</p>}
        </div>
      ) : null}
      {item.kind === "approval" ? (
        <div className="response-actions flex items-center gap-2 mt-2.5 flex-wrap">
          <button
            className={item.data?.tool ? BTN_ACCENT : BTN_PRIMARY}
            onClick={() => onResolve(item.id, "allow")}
          >
            {item.data?.tool ? approvalActionLabels(item.data.tool).allow : t("inbox.cardApprove")}
          </button>
          {/* Task-persistent standing grant (§25) — present only when the approval was
              raised inside an automation run AND the call can carry a tool+target rule.
              In-app only by construction: Slack mirrors render Approve/Deny buttons. */}
          {item.data?.task_id && item.data?.standing_target && (
            <button
              className={BTN_BORDERED}
              title={t("inbox.cardAllowEveryTimeTitle", {
                target: item.data.standing_target,
                task: item.data.task_title || t("inbox.cardThisAutomation"),
              })}
              onClick={() => onResolve(item.id, "always_task")}
            >
              {t("inbox.cardAllowEveryTime")}
            </button>
          )}
          <button
            className={item.data?.tool ? BTN_QUIET : BTN_BORDERED}
            onClick={() => onResolve(item.id, "deny")}
          >
            {item.data?.tool ? approvalActionLabels(item.data.tool).deny : t("inbox.cardDeny")}
          </button>
        </div>
      ) : isQuestion ? (
        <QuestionCard item={item} onResolve={onResolve} chip={chip} submitting={submitting} />
      ) : item.kind === "directory" ? (
        <div data-testid="inbox-directory-card">
          {/* WF-23 (Owner 2026-09-25, advisor journey): a folder request restored after a restart
              rendered with the raw English one-liner the backend stores and with no path and no
              access scope — the *live* card shows both. Same decision, same information, both
              states: localized head, the folder, and how much access is being granted. */}
          <h3 className="text-body">{t("access.dirreqHead")}</h3>
          {item.body && <p className="text-body text-muted mt-1.5">“{item.body}”</p>}
          <p className="text-caption text-muted mt-2">{t("inbox.cardFolderScope")}</p>
          <p className="text-body break-all mt-0.5" title={item.data?.path || ""} data-testid="inbox-directory-path">
            {item.data?.path || t("inbox.cardNoFolder")}
          </p>
          <p className="text-caption text-muted mt-0.5" data-testid="inbox-directory-access">
            {item.data?.writable ? t("access.allowWritingRw") : t("access.readOnly")}
          </p>
          <div className="response-actions flex items-center gap-2 mt-2.5">
          <button
            className={BTN_PRIMARY}
            disabled={!item.data?.path}
            title={item.data?.path || t("inbox.cardNoFolder")}
            onClick={() =>
              onResolve(
                item.id,
                JSON.stringify({ granted: true, path: item.data?.path || "", writable: !!item.data?.writable }),
              )
            }
          >
            {item.data?.path ? t("inbox.cardGrant") : t("inbox.cardGrantNoFolder")}
          </button>
          <button className={BTN_BORDERED} onClick={() => onResolve(item.id, JSON.stringify({ granted: false }))}>
            {t("inbox.cardDeny")}
          </button>
          </div>
        </div>
      ) : item.kind === "plan" ? (
        <div className="response-actions flex items-center gap-2 mt-2.5">
          <button
            className={BTN_PRIMARY}
            onClick={() => onResolve(item.id, JSON.stringify({ approved: true, mode: "interactive" }))}
          >
            {t("inbox.cardApprove")}
          </button>
          <button
            className={BTN_BORDERED}
            onClick={() => onResolve(item.id, JSON.stringify({ approved: false, feedback: "" }))}
          >
            {t("inbox.cardReject")}
          </button>
        </div>
      ) : (
        <div className="response-actions flex items-center gap-2 mt-2.5">
          <button className={BTN_BORDERED} onClick={() => onResolve(item.id, "seen")}>
            {t("common.dismiss")}
          </button>
        </div>
      )}
    </div>
  );
}

/** WF-29: clicking the notice's action must really resume the project, and a refusal must be
 * visible on the card (a click that does nothing is the defect we are fixing). */
async function props_continue(item: InboxItem, setNote: (text: string) => void) {
  const projectId = String(item.data?.project_id || "");
  const taskId = String(item.data?.task_id || "");
  if (!projectId) { setNote("这条通知没有带项目编号，无法续工"); return; }
  setNote("");
  const result = await continueProject(projectId, taskId || undefined);
  if (!result.ok) setNote(result.error || "续工失败");
}
