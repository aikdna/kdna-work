import { useEffect, useId, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { TodoItem } from "../types";
import { Icon } from "./Icon";

// 进度, inline in the conversation (owner decision 2026-09-16, spec §3 D6 rev):
//   `计划 2/4 ✓ · 用时 1m20s · 子智能体 1 运行中`
//
// One collapsible line. Each segment appears only when it has data — no plan, no clock, no
// subagent means that segment is simply absent, and with nothing to say the line renders
// nothing at all (the owner's rule: 有数据才显示，没有就不占位).
//
// The clock is measured from the turn's own start instant, which the app hands down
// (`startedAt`) because the app is also the one that knows when the turn ended. The protocol
// carries no turn duration, so there is nothing to quote — and inventing one would be the exact
// kind of fake status this product refuses.
//
// Step 5 (D15) narrowed what this line says: it is the LIVE line. The moment a turn ends, its
// elapsed time belongs to the answer that finished it, and the answer's identity row states it
// (`完成 8s`). Keeping a frozen duration in a line that floats between the transcript and the
// composer was the owner's "`> 用时 8s` 单独飘在正文下方" — a number attached to nothing.

// In-flight parent tool calls: explore, spawn_subagent and spawn_subagents all wait
// for reports in the current backend. A batch is still one parent call, so this
// count is not the number of individual child agents in the workspace.
export const SUBAGENT_TOOL = /^(explore|spawn_subagents?)$/;

export function formatDuration(ms: number): string {
  const total = Math.max(0, Math.round(ms / 1000));
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return minutes ? `${minutes}m${String(seconds).padStart(2, "0")}s` : `${seconds}s`;
}

export function TurnProgress({
  todo,
  running,
  subagents,
  startedAt,
  connected = true,
  onInterrupt,
  stopping = false,
  label,
  details,
}: {
  todo: TodoItem[];
  running: boolean;
  // Live subagent calls in this conversation (0 = the segment is not shown).
  subagents: number;
  // Wall-clock ms when the current turn started (App's turn_start stamp). Only read while
  // `running`; a finished turn's duration is the answer's, not this line's.
  startedAt?: number | null;
  /** **连接在不在**（F-06，2026-09-27）：断了之后这一轮**不可能还在往前跑**，
   *  计时就不许继续涨（也不留一个停住的假数字）——直接不显示这一段。 */
  connected?: boolean;
  /** Out-of-band hard stop handler rendered inline on the active progress row. */
  onInterrupt?: () => void;
  stopping?: boolean;
  label?: string;
  details?: ReactNode;
}) {
  const { t } = useTranslation();
  const statusId = useId();
  const [expanded, setExpanded] = useState(false);
  const [clock, setClock] = useState<{ startedAt: number; elapsedMs: number } | null>(null);

  useEffect(() => {
    if (!running || !connected || typeof startedAt !== "number" || !Number.isFinite(startedAt)) {
      // No live turn (or no connection) → no live clock. (The finished number lives on the answer.)
      // **F-06**：断线后 `running` 可能仍是 true（服务端那一轮的下落未知）⇒ 这里必须一起判 `connected`，
      // 否则时长会在"连接已断"的状态下继续涨。
      // A recovered running flag says nothing about when that turn started.
      setClock(null);
      return;
    }
    const tick = () => setClock({ startedAt, elapsedMs: Math.max(0, Date.now() - startedAt) });
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, [running, startedAt, connected]);

  const done = todo.filter((item) => item.status === "done").length;
  const parts: string[] = [];
  // **F-05（Owner 2026-09-27）**：那个 `✓` **只在真的做完了（`done === total`）时**才出现——
  // "计划 0/5 ✓"是把没做完说成做完了。两条词条同族：不带勾／带勾（本单预授权的那一条同族字面）。
  if (todo.length) parts.push(t(done === todo.length ? "progress.planDone" : "progress.plan",
    { done, total: todo.length }));
  if (running && connected && clock && clock.startedAt === startedAt)
    parts.push(t("progress.elapsed", { time: formatDuration(clock.elapsedMs) }));
  if (subagents > 0) parts.push(t("progress.subagents"));
  if (!label && !parts.length && !(running && onInterrupt)) return null;
  const summary = label && <span id={statusId} className="turn-progress-label truncate" role="status">{label}</span>;

  return (
    <div className="turn-progress" data-testid="turn-progress">
      <div className="turn-progress-head">
        {label && !todo.length && !details ? <div className="turn-progress-line">
          {summary}
          {parts.length > 0 && <span className="turn-progress-facts">{parts.join(" · ")}</span>}
        </div> : <button
          type="button"
          className="turn-progress-line"
          aria-expanded={expanded}
          aria-label={expanded ? t("progress.collapse") : t("progress.expand")}
          aria-describedby={label ? statusId : undefined}
          data-testid="turn-progress-toggle"
          onClick={() => setExpanded((v) => !v)}
        >
          <Icon name={expanded ? "chevronDown" : "chevronRight"} size={12} className="rail-chev" />
          {summary}
          {parts.length > 0 && <span className="turn-progress-facts">{parts.join(" · ")}</span>}
        </button>}
        {running && onInterrupt && (
          <button
            type="button"
            className="turn-progress-stop"
            data-testid="turn-progress-stop"
            aria-busy={stopping || undefined}
            title={t("composer.stopTitle")}
            onClick={onInterrupt}
          >
            <Icon name="stop" size={12} />
            <span>{stopping ? t("composer.stopping") : t("progress.stop")}</span>
          </button>
        )}
      </div>
      {expanded && todo.length > 0 && (
        <div className="turn-progress-plan" data-testid="turn-progress-plan">
          {todo.map((item, index) => (
            <div className={"turn-progress-item " + item.status} key={index}>
              <span className="rail-todo-mark" />
              <span>{item.content}</span>
            </div>
          ))}
        </div>
      )}
      {expanded && details && <div className="turn-progress-details">{details}</div>}
    </div>
  );
}
