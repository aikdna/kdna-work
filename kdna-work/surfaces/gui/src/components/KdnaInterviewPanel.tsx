import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  kdnaInterviewAnswer,
  kdnaInterviewStart,
  type KdnaCandidate,
  type KdnaInterviewState,
} from "../api";
import { BADGE, BADGE_TONES, BTN, BTN_ACCENT, CARD, HINT, INPUT, LABEL, T_BODY, T_CAPTION } from "./kdna-ui";

// Wave 6.2 interview panel — the Studio Interview Room. After extraction
// (W7.4), candidates may have real gaps (an axiom without a "when not", a
// role without a "does not act as"). This panel runs the anchored interview:
// the AI only asks about deterministic gaps, the human's answers are written
// in verbatim. On convergence the completed candidates flow back to the
// create form for per-card review (W6.3).

interface Props {
  intent: string;
  materials: { source: string; title: string; content: string }[];
  candidates: KdnaCandidate[];
  onCompleted: (candidates: KdnaCandidate[]) => void;
}

export function KdnaInterviewPanel({ intent, materials, candidates, onCompleted }: Props) {
  const { t } = useTranslation();
  const [state, setState] = useState<KdnaInterviewState | null>(null);
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const gapCount = candidates.filter(
    (c) =>
      (c.kind === "axiom" && (!c.applies_when || !c.not_when || !c.risk)) ||
      ((c.kind === "boundary" || c.kind === "value") && !c.risk) ||
      (c.kind === "role" && !c.not_when),
  ).length;

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await kdnaInterviewStart(intent, materials, candidates);
      if (r.ok) {
        setState(r);
        if (r.status === "converged" && r.candidates) onCompleted(r.candidates);
      } else {
        setError(r.note || r.error || t("create.interviewFailed"));
      }
    } catch {
      setError(t("create.interviewFailed"));
    } finally {
      setBusy(false);
    }
  };

  const submit = async (skip = false) => {
    if (!state?.session_id || busy) return;
    if (!skip && !answer.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const r = await kdnaInterviewAnswer(state.session_id, skip ? "" : answer.trim(), skip);
      if (r.ok) {
        setState(r);
        setAnswer("");
        if (r.status === "converged" && r.candidates) onCompleted(r.candidates);
      } else {
        setError(r.note || r.error || t("create.interviewFailed"));
      }
    } catch {
      setError(t("create.interviewFailed"));
    } finally {
      setBusy(false);
    }
  };

  if (gapCount === 0 && !state) return null;

  return (
    <div className={CARD + " p-4"}>
      <div className="flex items-baseline gap-2">
        <span className={LABEL}>{t("create.interviewTitle")}</span>
        {state?.progress && (
          <span className={`${BADGE} ${BADGE_TONES.neutral}`}>
            {t("create.interviewProgress", { done: state.progress.done, total: state.progress.total })}
          </span>
        )}
      </div>
      <p className={HINT}>{t("create.interviewHelp")}</p>

      {!state && (
        <button className={BTN_ACCENT + " mt-2"} onClick={start} disabled={busy}>
          {t("create.interviewButton", { count: gapCount })}
        </button>
      )}

      {state?.status === "in_progress" && state.question && (
        <div className="mt-3">
          <div className="flex items-center gap-2">
            {state.question_source === "template" && (
              <span className={`${BADGE} ${BADGE_TONES.neutral}`}>{t("create.interviewTemplate")}</span>
            )}
            {state.target && (
              <span className={T_CAPTION + " text-muted"}>
                {t("create.interviewAbout")}: {state.target.statement}
              </span>
            )}
          </div>
          <p className={T_BODY + " mt-1"}>{state.question}</p>
          <textarea
            className={INPUT + " min-h-[56px] resize-y mt-2"}
            placeholder={t("create.interviewAnswerPlaceholder")}
            value={answer}
            onChange={(e) => setAnswer(e.target.value)}
          />
          <div className="flex items-center gap-2 mt-2">
            <button className={BTN_ACCENT} onClick={() => submit(false)} disabled={busy || !answer.trim()}>
              {busy ? t("create.interviewAnswering") : t("create.interviewSubmit")}
            </button>
            <button className={BTN} onClick={() => submit(true)} disabled={busy}>
              {t("create.interviewSkip")}
            </button>
          </div>
        </div>
      )}

      {state?.status === "converged" && (
        <div className="mt-3">
          <p className={T_BODY}>{t("create.interviewConverged")}</p>
          <button className={BTN + " mt-2"} onClick={start} disabled={busy}>
            {t("create.interviewRestart")}
          </button>
        </div>
      )}

      {error && <p className={T_CAPTION + " text-danger mt-2"}>{error}</p>}
    </div>
  );
}
