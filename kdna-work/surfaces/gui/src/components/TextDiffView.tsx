import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { DeliverableDiff, DiffHunk, DiffLine } from "../api/projectDeliverables";
import "./TextDiffView.css";

const HUNK_RE = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/;

function parseUnifiedDiff(unified: string): DiffHunk[] {
  const hunks: DiffHunk[] = [];
  let current: DiffHunk | null = null;
  let oldLine = 0;
  let newLine = 0;
  for (const raw of unified.split(/\r?\n/)) {
    if (raw.startsWith("--- ") || raw.startsWith("+++ ")) continue;
    const match = HUNK_RE.exec(raw);
    if (match) {
      oldLine = Number(match[1]);
      newLine = Number(match[3]);
      current = {
        header: raw,
        old_start: oldLine,
        old_count: match[2] !== undefined ? Number(match[2]) : 1,
        new_start: newLine,
        new_count: match[4] !== undefined ? Number(match[4]) : 1,
        lines: [],
      };
      hunks.push(current);
      continue;
    }
    if (!current) continue;
    if (raw.startsWith("+")) {
      current.lines.push({ kind: "add", old_line: null, new_line: newLine++, text: raw.slice(1) });
    } else if (raw.startsWith("-")) {
      current.lines.push({ kind: "remove", old_line: oldLine++, new_line: null, text: raw.slice(1) });
    } else if (raw.startsWith(" ")) {
      current.lines.push({ kind: "context", old_line: oldLine++, new_line: newLine++, text: raw.slice(1) });
    }
  }
  return hunks;
}

type Segment =
  | { type: "lines"; lines: DiffLine[] }
  | { type: "fold"; id: string; lines: DiffLine[] };

function segmentHunkLines(hunkIndex: number, lines: DiffLine[], collapseThreshold: number): Segment[] {
  const segments: Segment[] = [];
  let idx = 0;
  let foldCounter = 0;
  while (idx < lines.length) {
    if (lines[idx].kind !== "context") {
      const start = idx;
      while (idx < lines.length && lines[idx].kind !== "context") idx += 1;
      segments.push({ type: "lines", lines: lines.slice(start, idx) });
      continue;
    }
    const start = idx;
    while (idx < lines.length && lines[idx].kind === "context") idx += 1;
    const run = lines.slice(start, idx);
    if (run.length > collapseThreshold) {
      const keepHead = 1;
      const keepTail = 1;
      segments.push({ type: "lines", lines: run.slice(0, keepHead) });
      segments.push({
        type: "fold",
        id: `${hunkIndex}-${foldCounter++}`,
        lines: run.slice(keepHead, run.length - keepTail),
      });
      segments.push({ type: "lines", lines: run.slice(run.length - keepTail) });
    } else {
      segments.push({ type: "lines", lines: run });
    }
  }
  return segments;
}

export interface TextDiffViewProps {
  diff: DeliverableDiff;
  /** Collapse consecutive unchanged context runs longer than this count. Default: 4. */
  collapseContextOver?: number;
  className?: string;
}

export function TextDiffView({ diff, collapseContextOver = 4, className = "" }: TextDiffViewProps) {
  const { i18n } = useTranslation();
  const isEn = (i18n.resolvedLanguage || i18n.language || "zh").toLowerCase().startsWith("en");
  const [expandedFolds, setExpandedFolds] = useState<Record<string, boolean>>({});

  const hunks = useMemo(() => {
    if (Array.isArray(diff.hunks) && diff.hunks.length > 0) return diff.hunks;
    if (diff.unified_diff) return parseUnifiedDiff(diff.unified_diff);
    return [];
  }, [diff.hunks, diff.unified_diff]);

  const fromLabel = isEn
    ? diff.from_label_en || (diff.from_draft_number ? `Draft ${diff.from_draft_number}` : "")
    : diff.from_label_zh || (diff.from_draft_number ? `第 ${diff.from_draft_number} 稿` : "");
  const toLabel = isEn
    ? diff.to_label_en || (diff.to_draft_number ? `Draft ${diff.to_draft_number}` : "")
    : diff.to_label_zh || (diff.to_draft_number ? `第 ${diff.to_draft_number} 稿` : "");
  const summary = isEn ? diff.summary_en : diff.summary_zh;

  const toggleFold = (foldId: string) => {
    setExpandedFolds((prev) => ({ ...prev, [foldId]: !prev[foldId] }));
  };

  return (
    <div className={`text-diff-view ${className}`.trim()} data-testid="text-diff-view">
      <div className="text-diff-header">
        <div className="text-diff-title">
          {fromLabel && toLabel ? (
            <span className="text-diff-range">
              {fromLabel} → {toLabel}
            </span>
          ) : null}
          {summary && <span className="text-diff-summary">{summary}</span>}
        </div>
        {diff.available && (
          <div className="text-diff-stats" aria-label={isEn ? "Diff line statistics" : "变更行数统计"}>
            <span className="text-diff-stat-add">+{diff.added_lines}</span>
            <span className="text-diff-stat-remove">-{diff.removed_lines}</span>
          </div>
        )}
      </div>

      {!diff.available ? (
        <p className="text-diff-empty" data-testid="text-diff-unavailable">
          {summary || (isEn ? "Text diff is not available for this revision." : "当前版本暂无法展示文本差异。")}
        </p>
      ) : hunks.length === 0 ? (
        <p className="text-diff-empty" data-testid="text-diff-identical">
          {summary || (isEn ? "No text differences between these drafts." : "两稿正文完全一致，无行级差异。")}
        </p>
      ) : (
        <div className="text-diff-body" role="region" aria-label={isEn ? "Revision text diff" : "版本文本差异"}>
          {hunks.map((hunk, hunkIdx) => {
            const segments = segmentHunkLines(hunkIdx, hunk.lines, collapseContextOver);
            return (
              <div key={`${hunk.header}-${hunkIdx}`} className="text-diff-hunk">
                <div className="text-diff-hunk-header">{hunk.header}</div>
                <table className="text-diff-table">
                  <tbody>
                    {segments.map((seg, segIdx) => {
                      if (seg.type === "fold" && !expandedFolds[seg.id]) {
                        return (
                          <tr key={`fold-${seg.id}`} className="text-diff-fold-row">
                            <td colSpan={4}>
                              <button
                                type="button"
                                className="text-diff-fold-btn"
                                onClick={() => toggleFold(seg.id)}
                                data-testid={`diff-expand-fold-${seg.id}`}
                              >
                                {isEn
                                  ? `Show ${seg.lines.length} unchanged lines`
                                  : `展开 ${seg.lines.length} 行未变内容`}
                              </button>
                            </td>
                          </tr>
                        );
                      }
                      const rows = seg.lines;
                      return rows.map((line, lineIdx) => (
                        <tr
                          key={`${hunkIdx}-${segIdx}-${lineIdx}`}
                          className={`text-diff-line text-diff-line--${line.kind}`}
                          data-diff-kind={line.kind}
                        >
                          <td className="text-diff-num" aria-hidden="true">
                            {line.old_line ?? ""}
                          </td>
                          <td className="text-diff-num" aria-hidden="true">
                            {line.new_line ?? ""}
                          </td>
                          <td className="text-diff-sign" aria-hidden="true">
                            {line.kind === "add" ? "+" : line.kind === "remove" ? "-" : " "}
                          </td>
                          <td className="text-diff-code">
                            <code>{line.text || " "}</code>
                          </td>
                        </tr>
                      ));
                    })}
                  </tbody>
                </table>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
