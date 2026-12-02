import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask } from "pdfjs-dist";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";

/** Read-only, one-page-at-a-time PDF view. No full-document canvas allocation. */
export function PdfPreview({ dataUrl }: { dataUrl: string }) {
  const { t } = useTranslation();
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null);
  const [page, setPage] = useState(1);
  const [zoom, setZoom] = useState("fit");
  const [width, setWidth] = useState(640);
  const [error, setError] = useState("");
  const [rendering, setRendering] = useState(false);
  const [retry, setRetry] = useState(0);
  const holder = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = holder.current;
    if (!el) return;
    const measure = () => setWidth(Math.max(100, el.clientWidth || 640));
    measure();
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : null;
    observer?.observe(el);
    window.addEventListener("resize", measure);
    return () => { observer?.disconnect(); window.removeEventListener("resize", measure); };
  }, []);

  useEffect(() => {
    let cancelled = false;
    let task: PDFDocumentLoadingTask | undefined;
    setDoc(null); setPage(1); setError(""); setZoom("fit");
    void import("pdfjs-dist").then(async (pdfjs) => {
      if (cancelled) return;
      pdfjs.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;
      const bytes = Uint8Array.from(atob(dataUrl.split(",")[1] || ""), (c) => c.charCodeAt(0));
      task = pdfjs.getDocument({ data: bytes, isEvalSupported: false });
      const loaded = await task.promise;
      if (!cancelled) setDoc(loaded);
    }).catch((e: unknown) => { if (!cancelled) setError(e instanceof Error ? e.message : String(e)); });
    return () => { cancelled = true; void Promise.resolve(task?.destroy()).catch(() => undefined); };
  }, [dataUrl, retry]);

  useEffect(() => {
    let cancelled = false;
    let task: RenderTask | undefined;
    const el = holder.current;
    if (!doc || !el) return;
    el.replaceChildren(); setRendering(true); setError("");
    void doc.getPage(page).then(async (pdfPage) => {
      if (cancelled) return;
      const base = pdfPage.getViewport({ scale: 1 });
      const scale = zoom === "fit" ? width / base.width : Number(zoom);
      const viewport = pdfPage.getViewport({ scale });
      // Bound raster allocation even for an unusually tall PDF page or high-DPI screen.
      const pixels = viewport.width * viewport.height;
      if (!Number.isFinite(pixels) || pixels <= 0) throw new Error(t("rail.invalidPdfPage"));
      const density = Math.min(window.devicePixelRatio || 1, 2, Math.sqrt(16000000 / pixels), 16384 / viewport.width, 16384 / viewport.height);
      const raster = pdfPage.getViewport({ scale: scale * density });
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.floor(raster.width));
      canvas.height = Math.max(1, Math.floor(raster.height));
      canvas.style.width = `${viewport.width}px`; canvas.style.height = `${viewport.height}px`;
      canvas.className = "artifact-pdf-canvas";
      canvas.setAttribute("role", "img"); canvas.setAttribute("aria-label", t("rail.pdfPage", { page }));
      const context = canvas.getContext("2d");
      if (!context) throw new Error(t("rail.canvasUnavailable"));
      task = pdfPage.render({ canvasContext: context, viewport: raster });
      await task.promise;
      if (!cancelled) { el.replaceChildren(canvas); setRendering(false); }
    }).catch((e: unknown) => {
      if (!cancelled) { setError(e instanceof Error ? e.message : String(e)); setRendering(false); }
    });
    return () => { cancelled = true; task?.cancel(); el.replaceChildren(); };
  }, [doc, page, zoom, width, t]);

  return <div className="pdf-preview">
    <div className="artifact-toolbar pdf-toolbar" aria-label={t("rail.pdfControls")}>
      <button className="artifact-control" disabled={!doc || page <= 1} onClick={() => setPage((p) => p - 1)}>{t("rail.previousPage")}</button>
      <span className="pdf-page-count" aria-live="polite">{doc ? `${page} / ${doc.numPages}` : "—"}</span>
      <button className="artifact-control" disabled={!doc || page >= doc.numPages} onClick={() => setPage((p) => p + 1)}>{t("rail.nextPage")}</button>
      <select className="artifact-control" aria-label={t("rail.pdfZoom")} value={zoom} onChange={(e) => setZoom(e.target.value)} disabled={!doc}>
        <option value="fit">{t("rail.fitWidth")}</option>
        {[0.5, 0.75, 1, 1.25, 1.5, 2].map((scale) => <option key={scale} value={String(scale)}>{scale * 100}%</option>)}
      </select>
      <button className="artifact-control" disabled={!doc} onClick={() => setZoom("fit")}>{t("rail.fitWidth")}</button>
    </div>
    {error ? <div className="rail-error artifact-status" role="status">{t("rail.renderPdfFailed", { error })} <button className="artifact-control" onClick={() => setRetry((v) => v + 1)}>{t("rail.retry")}</button></div>
      : (!doc || rendering) && <div className="rail-muted artifact-status" role="status">{t("rail.renderPdf")}</div>}
    <div className="pdf-page-holder" ref={holder} />
  </div>;
}
