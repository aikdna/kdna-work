// ResultCard — W-7 T2 delivery result card (交付结果卡片).
//
// A satellite artifact (mp4/ppt/jpg) delivered back into the conversation as a
// PURE-presentation card: three zones driven by `subject_kind` (satellite-neutral,
// no per-satellite UI), no review/approval affordance (product-interaction-principles
// §3 对/错 护栏).
//
//   zone 1  preview   — video → HTML5 (range-request streaming), slide → page turn
//                       (native iframe for html/pdf, reveal for office binaries),
//                       image → lightbox.
//   zone 2  summary   — gate result + the agent's one-line conclusion.
//   zone 3  deep-dive — perception report / evidence chain / receipt (collapsed by default).
//
// Minimum field set (Owner #6-2 硬性): artifact path + receipt path + gate result +
// one-line summary. Missing any → the card degrades to a "receipt link + text" form
// (Owner #2 硬性) — it NEVER renders a field-less full card and NEVER throws.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { ResultData } from "../types";
import { revealArtifact } from "../api";
import { useArtifactStream } from "../useArtifactStream";
import { Icon } from "./Icon";

const MISSING = (r: ResultData) =>
  !r.artifact_path || !r.receipt_path || !r.gate_result || !r.summary;

function PreviewZone({
  result,
  sessionId,
}: {
  result: ResultData;
  sessionId?: string;
}) {
  const { t } = useTranslation();
  const [lightbox, setLightbox] = useState(false);

  const src = useArtifactStream(sessionId, result.artifact_path);
  const kind = result.subject_kind;
  const lower = (result.artifact_path || "").toLowerCase();

  const reveal = (path?: string) => {
    if (sessionId && path) void revealArtifact(sessionId, path, "open");
  };

  if (kind === "video" || lower.endsWith(".mp4") || lower.endsWith(".mov") || lower.endsWith(".webm") || lower.endsWith(".m4v")) {
    return (
      <div className="result-preview" data-testid="result-preview-video">
        {src ? (
          <video className="result-video" src={src} controls preload="metadata" />
        ) : (
          <div className="result-preview-empty">{result.artifact_path}</div>
        )}
      </div>
    );
  }

  if (kind === "image" || /\.(png|jpe?g|webp|gif)$/.test(lower)) {
    return (
      <div className="result-preview" data-testid="result-preview-image">
        {src ? (
          <>
            <button type="button" onClick={() => setLightbox(true)} className="result-img-btn">
              <img className="result-image" src={src} alt={result.artifact_path} />
            </button>
            {lightbox && (
              <div className="result-lightbox" data-testid="result-lightbox" onClick={() => setLightbox(false)}>
                <img className="result-lightbox-img" src={src} alt={result.artifact_path} />
              </div>
            )}
          </>
        ) : (
          <div className="result-preview-empty">{result.artifact_path}</div>
        )}
      </div>
    );
  }

  // slide: native pagination for html/pdf/svg (browser page nav = 翻页);
  // office binaries (pptx) can't be rendered inline — reveal-to-open is the
  // honest affordance (matches read_artifact's kind:"office" treatment).
  if (kind === "slide" || /\.(html?|pdf|svg|pptx?|ppt)$/.test(lower)) {
    const inline = /\.(html?|pdf|svg)$/.test(lower);
    return (
      <div className="result-preview" data-testid="result-preview-slide">
        {inline && src ? (
          <iframe className="result-slide" src={src} title={result.artifact_path} sandbox="" referrerPolicy="no-referrer" />
        ) : (
          <div className="result-slide-fallback">
            <button type="button" className="result-open-btn" onClick={() => reveal(result.artifact_path)}>
              {t("result.openArtifact")}
            </button>
          </div>
        )}
      </div>
    );
  }

  return null;
}

export function ResultCard({
  result,
  sessionId,
}: {
  result: ResultData;
  sessionId?: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const degraded = !!result.degraded || MISSING(result);
  const receiptUrl = useArtifactStream(sessionId, degraded ? result.receipt_path : undefined);

  if (degraded) {
    // Degraded form (Owner #2 硬性): receipt link + text, never a field-less card.
    return (
      <article className="result-card rounded-tokcard border border-line bg-panel overflow-hidden" data-testid="result-card-degraded">
        <header className="result-card-head px-3.5 py-2 border-b border-line flex items-center gap-2">
          <Icon name="x" size={14} />
          <span className="text-xs font-semibold">{t("result.degradedTitle")}</span>
        </header>
        <div className="px-3.5 py-2.5 flex flex-col gap-1.5">
          {result.summary && <p className="text-sm leading-relaxed">{result.summary}</p>}
          {result.receipt_path && (
            <a
              className="text-xs text-accent hover:underline break-all"
              href={receiptUrl}
            >
              {result.receipt_path}
            </a>
          )}
          {result.artifact_path && !result.receipt_path && (
            <span className="text-xs text-muted break-all">{result.artifact_path}</span>
          )}
        </div>
      </article>
    );
  }

  return (
    <article className="result-card rounded-tokcard border border-line bg-panel overflow-hidden" data-testid="result-card">
        <header className="result-card-head px-3.5 py-2 border-b border-line flex items-center gap-2">
        <Icon name="file" size={14} />
        <span className="text-xs font-semibold">{t("result.who")}</span>
        <span className="ml-auto text-xs text-faint">{result.subject_kind}</span>
      </header>

      <PreviewZone result={result} sessionId={sessionId} />

      <div className="px-3.5 py-2.5 flex flex-col gap-1.5" data-testid="result-summary">
        <div className="flex items-baseline gap-2">
          <span className="text-xs text-faint shrink-0">{t("result.gateResult")}</span>
          <span
            className={
              "text-xs font-medium " +
              (String(result.gate_result).toLowerCase() === "passed"
                ? "text-ok"
                : "text-muted")
            }
          >
            {result.gate_result}
          </span>
        </div>
        <p className="text-sm leading-relaxed">{result.summary}</p>
      </div>

      <div className="px-3.5 py-1.5 border-t border-line text-xs text-faint flex flex-wrap gap-x-3 gap-y-0.5">
        <span data-testid="result-artifact-path" className="break-all">{result.artifact_path}</span>
        <span data-testid="result-receipt-path" className="break-all">{result.receipt_path}</span>
      </div>

      <button
        type="button"
        className="result-deepdive-head flex items-center gap-1.5 px-3.5 py-1.5 text-xs text-faint hover:text-muted"
        onClick={() => setOpen((v) => !v)}
        data-testid="result-deepdive-toggle"
      >
        <Icon name="chevronDown" size={12} className={"transition-transform" + (open ? " rotate-180" : "")} />
        {open ? t("result.collapse") : t("result.deepDive")}
      </button>
      {open && (
        <div className="px-3.5 pb-2.5 flex flex-col gap-1.5" data-testid="result-deepdive">
          {result.raw_receipt != null && (
            <pre className="rounded-lg border border-line bg-paper px-2.5 py-1.5 font-mono text-xs leading-relaxed text-muted whitespace-pre-wrap break-words max-h-56 overflow-auto">
              {typeof result.raw_receipt === "string"
                ? result.raw_receipt
                : JSON.stringify(result.raw_receipt, null, 2)}
            </pre>
          )}
          {result.receipts && result.receipts.length > 0 && (
            <pre className="rounded-lg border border-line bg-paper px-2.5 py-1.5 font-mono text-xs leading-relaxed text-muted whitespace-pre-wrap break-words max-h-56 overflow-auto">
              {JSON.stringify(result.receipts, null, 2)}
            </pre>
          )}
        </div>
      )}
    </article>
  );
}
