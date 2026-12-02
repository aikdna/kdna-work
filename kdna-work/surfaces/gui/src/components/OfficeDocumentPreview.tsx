import { useCallback, useEffect, useMemo, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import {
  fetchOfficePreview,
  isPreviewableOfficePath,
  type DocxBlock,
  type DocxListItemBlock,
  type DocxPreviewData,
  type FetchOfficePreviewParams,
  type OfficePreviewResponse,
  type PptxPreviewData,
} from "../api/officePreview";
import { Icon } from "./Icon";
import "./OfficeDocumentPreview.css";

const officeKindLabel = (name: string) => (/\.ppt[xm]?$/i.test(name) ? "PowerPoint" : "Word");

function localizePreviewError(code: string | undefined, fallback: string, isEn: boolean): string {
  switch (code) {
    case "corrupt_office_file":
      return isEn
        ? "The file appears damaged or uses an invalid Office archive structure."
        : "文件可能已损坏，或不符合标准 Office 压缩结构。";
    case "archive_too_large":
    case "zip_entry_too_large":
    case "zip_bomb_detected":
    case "zip_entry_limit_exceeded":
      return isEn
        ? "This document exceeds inline preview safety limits."
        : "该文档超出内联预览安全限制，请在系统应用中打开查看。";
    case "unsafe_xml_entity":
      return isEn
        ? "Inline preview blocked disallowed XML entity declarations in this file."
        : "检测到不安全的 XML 实体声明，内联预览已安全拦截。";
    case "path_escapes_workspace":
      return isEn
        ? "File path is outside the allowed session workspace."
        : "文件路径超出当前会话工作区边界。";
    case "assistant_session_unavailable":
    case "assistant_project_session_unavailable":
    case "account_context_changed":
      return isEn
        ? "Protected session access is unavailable for this preview."
        : "受保护会话鉴权不可用，无法读取该预览。";
    case "file_not_found":
      return isEn
        ? "File could not be found in the current workspace."
        : "当前工作区中未找到该文件。";
    default:
      return fallback;
  }
}

function OfficeTable({ rows }: { rows: string[][] }) {
  if (!rows.length) return null;
  const [header, ...body] = rows;
  return (
    <div className="office-table-wrap">
      <table className="office-table">
        <thead>
          <tr>
            {header.map((cell, idx) => (
              <th key={idx}>{cell}</th>
            ))}
          </tr>
        </thead>
        {body.length > 0 && (
          <tbody>
            {body.map((row, rIdx) => (
              <tr key={rIdx}>
                {row.map((cell, cIdx) => (
                  <td key={cIdx}>{cell}</td>
                ))}
              </tr>
            ))}
          </tbody>
        )}
      </table>
    </div>
  );
}

type DocxGroupedItem =
  | { kind: "block"; block: Exclude<DocxBlock, DocxListItemBlock> }
  | { kind: "list"; ordered: boolean; items: DocxListItemBlock[] };

function groupDocxBlocks(blocks: DocxBlock[]): DocxGroupedItem[] {
  const out: DocxGroupedItem[] = [];
  for (const block of blocks) {
    if (block.type === "list_item") {
      const prev = out[out.length - 1];
      if (prev && prev.kind === "list" && prev.ordered === block.ordered) {
        prev.items.push(block);
      } else {
        out.push({ kind: "list", ordered: block.ordered, items: [block] });
      }
    } else {
      out.push({ kind: "block", block });
    }
  }
  return out;
}

function DocxHeading({ level, text }: { level: number; text: string }) {
  const clamped = Math.min(Math.max(Math.round(level) || 1, 1), 6);
  const cls = `office-docx-h office-docx-h-${clamped}`;
  switch (clamped) {
    case 1:
      return <h1 className={cls}>{text}</h1>;
    case 2:
      return <h2 className={cls}>{text}</h2>;
    case 3:
      return <h3 className={cls}>{text}</h3>;
    case 4:
      return <h4 className={cls}>{text}</h4>;
    case 5:
      return <h5 className={cls}>{text}</h5>;
    default:
      return <h6 className={cls}>{text}</h6>;
  }
}

function DocxView({
  data,
  isEn,
  canOpenOriginal,
  onOpenOriginal,
  openOriginalLabel,
}: {
  data: DocxPreviewData;
  isEn: boolean;
  canOpenOriginal: boolean;
  onOpenOriginal?: () => void;
  openOriginalLabel: string;
}) {
  const grouped = useMemo(() => groupDocxBlocks(data.blocks), [data.blocks]);
  const statsSummary = isEn
    ? `${data.stats.paragraphs} paragraphs · ${data.stats.tables} tables · ${data.stats.characters.toLocaleString()} chars`
    : `${data.stats.paragraphs} 段 · ${data.stats.tables} 张表 · ${data.stats.characters.toLocaleString()} 字`;

  return (
    <div className="office-preview office-docx" data-testid="office-docx-preview">
      <div className="office-preview-bar">
        <div className="office-preview-meta">
          <span className="office-kind-badge">{"DOCX"}</span>
          <span className="office-stats-text" data-testid="office-docx-stats">
            {statsSummary}
          </span>
        </div>
        {canOpenOriginal && onOpenOriginal && (
          <button
            type="button"
            className="office-action-btn"
            data-testid="office-open-original"
            onClick={onOpenOriginal}
          >
            <Icon name="panelOpen" size={13} />
            <span>{openOriginalLabel}</span>
          </button>
        )}
      </div>

      <article className="office-docx-page">
        {grouped.length === 0 ? (
          <p className="office-empty-note">
            {isEn
              ? "No extractable text was found in this Word document."
              : "未在此 Word 文档中提取到可展示的文本内容。"}
          </p>
        ) : (
          grouped.map((entry, idx) => {
            if (entry.kind === "list") {
              const ListTag = entry.ordered ? "ol" : "ul";
              return (
                <ListTag
                  key={idx}
                  className={`office-docx-list ${entry.ordered ? "ordered" : "unordered"}`}
                >
                  {entry.items.map((item, iIdx) => (
                    <li
                      key={iIdx}
                      className="office-docx-list-item"
                      data-indent={Math.min(Math.max(item.level || 0, 0), 4)}
                    >
                      {item.text}
                    </li>
                  ))}
                </ListTag>
              );
            }
            const { block } = entry;
            if (block.type === "heading") {
              return <DocxHeading key={idx} level={block.level} text={block.text} />;
            }
            if (block.type === "table") {
              return <OfficeTable key={idx} rows={block.rows} />;
            }
            return (
              <p key={idx} className="office-docx-paragraph">
                {block.text}
              </p>
            );
          })
        )}

        {data.truncated && (
          <p className="office-truncated-banner" role="status" data-testid="office-truncated-note">
            {isEn
              ? "Document preview is truncated for responsiveness. Open the original file to view everything."
              : "文档内容较长，已截断部分内容以保持流畅。请打开原件查看完整内容。"}
          </p>
        )}
      </article>
    </div>
  );
}

function PptxView({
  data,
  isEn,
  canOpenOriginal,
  onOpenOriginal,
  openOriginalLabel,
}: {
  data: PptxPreviewData;
  isEn: boolean;
  canOpenOriginal: boolean;
  onOpenOriginal?: () => void;
  openOriginalLabel: string;
}) {
  const [activeIdx, setActiveIdx] = useState(0);
  const [notesOpen, setNotesOpen] = useState(false);

  const slides = data.slides;
  const total = slides.length;
  const safeIdx = total > 0 ? Math.min(activeIdx, total - 1) : 0;
  const current = total > 0 ? slides[safeIdx] : null;

  useEffect(() => {
    setActiveIdx(0);
    setNotesOpen(false);
  }, [data]);

  const goPrev = useCallback(() => {
    setActiveIdx((prev) => Math.max(0, prev - 1));
  }, []);

  const goNext = useCallback(() => {
    setActiveIdx((prev) => Math.min(Math.max(total - 1, 0), prev + 1));
  }, [total]);

  const handleDeckKeyDown = useCallback(
    (event: ReactKeyboardEvent<HTMLDivElement>) => {
      if (total <= 1) return;
      if (event.key === "ArrowLeft") {
        event.preventDefault();
        goPrev();
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        goNext();
      } else if (event.key === "Home") {
        event.preventDefault();
        setActiveIdx(0);
      } else if (event.key === "End") {
        event.preventDefault();
        setActiveIdx(total - 1);
      }
    },
    [goPrev, goNext, total],
  );

  // Allow Left/Right arrow slide switching when focus is outside form inputs.
  useEffect(() => {
    if (total <= 1) return;
    const onWindowKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      if (event.key === "ArrowLeft") {
        event.preventDefault();
        goPrev();
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        goNext();
      }
    };
    window.addEventListener("keydown", onWindowKeyDown);
    return () => window.removeEventListener("keydown", onWindowKeyDown);
  }, [goPrev, goNext, total]);

  const prevLabel = isEn ? "Previous slide" : "上一页";
  const nextLabel = isEn ? "Next slide" : "下一页";
  const notesLabel = isEn ? "Speaker notes" : "演讲者备注";
  const slideAriaLabel = isEn
    ? "Presentation preview, use left and right arrow keys to switch slides"
    : "演示文稿预览，可用左右方向键切换幻灯片";

  return (
    <div
      className="office-preview office-pptx"
      data-testid="office-pptx-preview"
      tabIndex={0}
      aria-label={slideAriaLabel}
      onKeyDown={handleDeckKeyDown}
    >
      <div className="office-preview-bar">
        <div className="office-preview-meta">
          <span className="office-kind-badge">{"PPTX"}</span>
          <span className="office-stats-text" data-testid="office-pptx-counter">
            {total > 0
              ? isEn
                ? `Slide ${current!.index} / ${data.slide_count}`
                : `第 ${current!.index} / ${data.slide_count} 页`
              : isEn
                ? "0 slides"
                : "0 页"}
          </span>
        </div>

        <div className="office-pptx-controls">
          <button
            type="button"
            className="office-nav-btn"
            data-testid="office-pptx-prev"
            aria-label={prevLabel}
            title={prevLabel}
            disabled={safeIdx <= 0}
            onClick={goPrev}
          >
            {"←"}
          </button>
          <button
            type="button"
            className="office-nav-btn"
            data-testid="office-pptx-next"
            aria-label={nextLabel}
            title={nextLabel}
            disabled={safeIdx >= total - 1}
            onClick={goNext}
          >
            {"→"}
          </button>
          {canOpenOriginal && onOpenOriginal && (
            <button
              type="button"
              className="office-action-btn"
              data-testid="office-open-original"
              onClick={onOpenOriginal}
            >
              <Icon name="panelOpen" size={13} />
              <span>{openOriginalLabel}</span>
            </button>
          )}
        </div>
      </div>

      {total > 1 && (
        <div
          className="office-pptx-pager"
          role="navigation"
          aria-label={isEn ? "Slide selector" : "幻灯片页码"}
        >
          {slides.map((slide, idx) => (
            <button
              key={slide.index}
              type="button"
              className={`office-pptx-pill ${idx === safeIdx ? "active" : ""}`}
              data-testid={`office-pptx-pill-${slide.index}`}
              aria-pressed={idx === safeIdx}
              aria-current={idx === safeIdx ? "step" : undefined}
              title={slide.title || (isEn ? `Slide ${slide.index}` : `第 ${slide.index} 页`)}
              onClick={() => setActiveIdx(idx)}
            >
              {slide.index}
            </button>
          ))}
        </div>
      )}

      <div className="office-pptx-body">
        {!current ? (
          <p className="office-empty-note">
            {isEn
              ? "This presentation has no slides."
              : "此演示文稿暂无幻灯片内容。"}
          </p>
        ) : (
          <>
            <section className="office-pptx-stage" data-testid="office-pptx-stage">
              <div className="office-pptx-stage-head">
                <span className="office-pptx-stage-num">
                  {isEn ? `Slide ${current.index}` : `幻灯片 ${current.index}`}
                </span>
                {total > 1 && (
                  <span className="office-pptx-kbd-hint">
                    {isEn ? "← / → to navigate" : "← / → 切页"}
                  </span>
                )}
              </div>

              {current.title && (
                <h3 className="office-pptx-title" data-testid="office-pptx-title">
                  {current.title}
                </h3>
              )}

              {current.body_lines.length > 0 && (
                <ul className="office-pptx-lines" data-testid="office-pptx-lines">
                  {current.body_lines.map((line, lIdx) => (
                    <li key={lIdx} className="office-pptx-line">
                      {line}
                    </li>
                  ))}
                </ul>
              )}

              {current.tables.map((tbl, tIdx) => (
                <OfficeTable key={tIdx} rows={tbl} />
              ))}

              {!current.title && current.body_lines.length === 0 && current.tables.length === 0 && (
                <p className="office-empty-note">
                  {isEn
                    ? "No extractable text on this slide (it may contain only images or visual shapes)."
                    : "本页未提取到文本（可能仅包含图片或图形元素）。"}
                </p>
              )}
            </section>

            {current.notes && (
              <div className="office-pptx-notes" data-testid="office-pptx-notes">
                <button
                  type="button"
                  className="office-pptx-notes-toggle"
                  data-testid="office-pptx-notes-toggle"
                  aria-expanded={notesOpen}
                  onClick={() => setNotesOpen((prev) => !prev)}
                >
                  <Icon name={notesOpen ? "chevronDown" : "chevronRight"} size={14} />
                  <span>{notesLabel}</span>
                </button>
                {notesOpen && (
                  <div className="office-pptx-notes-body" data-testid="office-pptx-notes-body">
                    {current.notes}
                  </div>
                )}
              </div>
            )}
          </>
        )}

        {data.truncated && (
          <p className="office-truncated-banner" role="status" data-testid="office-truncated-note">
            {isEn
              ? "Presentation preview is truncated. Open the original file to view all slides."
              : "演示文稿页数或内容较长，已截断部分内容。请打开原件查看完整版本。"}
          </p>
        )}
      </div>
    </div>
  );
}

export interface OfficeDocumentPreviewProps {
  sessionId: string;
  path: string;
  name: string;
  reloadKey?: number;
  historical?: boolean;
  replyId?: string | null;
  fromReply?: boolean;
  protectedSession?: boolean;
  canOpenOriginal?: boolean;
  onOpenOriginal?: () => void;
  initialData?: OfficePreviewResponse | null;
  fetcher?: (params: FetchOfficePreviewParams) => Promise<OfficePreviewResponse>;
}

export function OfficeDocumentPreview({
  sessionId,
  path,
  name,
  reloadKey = 0,
  historical = false,
  replyId = null,
  fromReply = false,
  canOpenOriginal = false,
  onOpenOriginal,
  initialData = null,
  fetcher = fetchOfficePreview,
}: OfficeDocumentPreviewProps) {
  const { t, i18n } = useTranslation();
  const isEn = (i18n.resolvedLanguage || i18n.language || "zh").toLowerCase().startsWith("en");
  const previewable = isPreviewableOfficePath(name || path);

  const [retrySeq, setRetrySeq] = useState(0);
  const [response, setResponse] = useState<OfficePreviewResponse | null>(initialData);
  const [loading, setLoading] = useState<boolean>(previewable && initialData === null);

  useEffect(() => {
    if (initialData !== null) {
      setResponse(initialData);
      setLoading(false);
      return;
    }
    if (!previewable) {
      setResponse(null);
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    let active = true;
    setLoading(true);
    setResponse(null);

    fetcher({
      path,
      sessionId,
      history: historical,
      replyId,
      signal: controller.signal,
    }).then((result) => {
      if (!active || controller.signal.aborted) return;
      setResponse(result);
      setLoading(false);
    });

    return () => {
      active = false;
      controller.abort();
    };
  }, [sessionId, path, name, reloadKey, historical, replyId, retrySeq, previewable, initialData, fetcher]);

  const openOriginalLabel = t("rail.openOriginal");

  if (!previewable) {
    return (
      <div className="artifact-open-prompt office-fallback" data-testid="office-fallback-prompt">
        <Icon name="panelOpen" size={28} />
        <p>{t("rail.officeNoPreview", { kind: officeKindLabel(name) })}</p>
        <p>
          {t(
            fromReply
              ? "rail.replyArtifactOffice"
              : historical
                ? "rail.taskArtifactOffice"
                : "rail.officeFallback",
          )}
        </p>
        {canOpenOriginal && onOpenOriginal && (
          <button
            type="button"
            className="office-action-btn"
            data-testid="office-fallback-open"
            onClick={onOpenOriginal}
          >
            {openOriginalLabel}
          </button>
        )}
      </div>
    );
  }

  if (loading) {
    return (
      <div className="office-loading" role="status" data-testid="office-preview-loading">
        {t("common.loading")}
      </div>
    );
  }

  if (!response || !response.ok) {
    const showDetail =
      response &&
      !response.ok &&
      response.code &&
      response.code !== "network_error" &&
      response.code !== "http_404";
    const detailText =
      showDetail && response && !response.ok
        ? localizePreviewError(response.code, response.error, isEn)
        : "";

    return (
      <div className="artifact-open-prompt office-fallback" data-testid="office-fallback-prompt">
        <Icon name="panelOpen" size={28} />
        <p>{t("rail.officeNoPreview", { kind: officeKindLabel(name) })}</p>
        <p>
          {t(
            fromReply
              ? "rail.replyArtifactOffice"
              : historical
                ? "rail.taskArtifactOffice"
                : "rail.officeFallback",
          )}
        </p>
        {detailText && (
          <p className="office-error-detail" role="alert" data-testid="office-error-detail">
            {detailText}
          </p>
        )}
        <div className="office-fallback-actions">
          <button
            type="button"
            className="office-action-btn"
            data-testid="office-fallback-retry"
            onClick={() => setRetrySeq((seq) => seq + 1)}
          >
            {t("rail.retry")}
          </button>
          {canOpenOriginal && onOpenOriginal && (
            <button
              type="button"
              className="office-action-btn"
              data-testid="office-fallback-open"
              onClick={onOpenOriginal}
            >
              {openOriginalLabel}
            </button>
          )}
        </div>
      </div>
    );
  }

  if (response.kind === "docx") {
    return (
      <DocxView
        data={response}
        isEn={isEn}
        canOpenOriginal={canOpenOriginal}
        onOpenOriginal={onOpenOriginal}
        openOriginalLabel={openOriginalLabel}
      />
    );
  }

  return (
    <PptxView
      data={response}
      isEn={isEn}
      canOpenOriginal={canOpenOriginal}
      onOpenOriginal={onOpenOriginal}
      openOriginalLabel={openOriginalLabel}
    />
  );
}
