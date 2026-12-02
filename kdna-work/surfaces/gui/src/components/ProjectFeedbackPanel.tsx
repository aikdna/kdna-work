import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { getProjectFeedback, importProjectFeedback, prepareProjectFeedback, type PreparedProjectFeedback, type ProjectFeedbackEntry, type ProjectFeedbackResult } from "../api";
import { MAX_ATTACHMENT_BYTES, MAX_ATTACHMENT_TEXT } from "../attach";
import { chooseFolder } from "../tauri";
import type { RailProject } from "../projectView";

async function fileBytes(file: File): Promise<string> {
  const buffer = typeof file.arrayBuffer === "function" ? await file.arrayBuffer() : await new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = reader.onabort = () => reject(new Error("file_read_failed"));
    reader.readAsArrayBuffer(file);
  });
  const bytes = new Uint8Array(buffer);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(binary);
}

/** Mounted with key=project.id: close/switch destroys the whole import lifecycle. */
export function ProjectFeedbackPanel({ project, onClose, onCompose }: { project: Pick<RailProject, "id" | "title" | "workspace">; onClose: () => void; onCompose?: (draft: PreparedProjectFeedback) => boolean }) {
  const { t } = useTranslation();
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const [root, setRoot] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [manual, setManual] = useState(false);
  const [preview, setPreview] = useState("");
  const [render, setRender] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [pending, setPending] = useState<ProjectFeedbackEntry[]>([]);
  const [page, setPage] = useState(0);
  const alive = useRef(false);
  const lock = useRef(false);
  const readSeq = useRef(0);
  const errorRef = useRef<HTMLParagraphElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const button = "min-h-6 rounded border border-line px-2 py-1 text-caption hover:bg-paper focus-visible:ring-2 focus-visible:ring-ink disabled:opacity-50 touch-manipulation";
  const input = "w-full min-h-8 rounded border border-line bg-panel px-2 py-1 text-base text-ink focus-visible:ring-2 focus-visible:ring-ink";
  const refusal = (r: ProjectFeedbackResult) => (r.rejections || []).map((e) => `${e.detail || e.code} (${e.code})`).join("; ") || t("projects.feedbackFailed");
  const refresh = async () => {
    const seq = ++readSeq.current;
    setLoading(true);
    try {
      const result = await getProjectFeedback(project.id);
      if (!alive.current || seq !== readSeq.current) return;
      if (!result.ok || result.project_id !== project.id) throw new Error(refusal(result));
      setPending(result.pending || []);
      setPage(0);
    } catch (e) {
      if (alive.current && seq === readSeq.current) setError(String((e as Error).message));
    } finally {
      if (alive.current && seq === readSeq.current) setLoading(false);
    }
  };
  useEffect(() => {
    alive.current = true;
    closeRef.current?.focus();
    void refresh();
    return () => { alive.current = false; readSeq.current += 1; };
    // The parent remounts this panel when its project changes.
  }, [project.id]);
  useEffect(() => { if (error) errorRef.current?.focus(); }, [error]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); onClose(); return; }
      if (event.key !== "Tab") return;
      const controls = Array.from(dialogRef.current?.querySelectorAll<HTMLElement>(
        'button:not(:disabled), input:not(:disabled), summary, [tabindex="0"]',
      ) || []).filter((element) => !element.closest("fieldset:disabled"));
      const first = controls[0];
      const last = controls[controls.length - 1];
      if (event.shiftKey && (document.activeElement === first || !controls.includes(document.activeElement as HTMLElement))) {
        event.preventDefault(); last?.focus();
      } else if (!event.shiftKey && (document.activeElement === last || !controls.includes(document.activeElement as HTMLElement))) {
        event.preventDefault(); first?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  const pickRoot = async () => {
    if (lock.current) return;
    lock.current = true; setBusy(true);
    try {
      const chosen = await chooseFolder(true);
      if (alive.current && chosen) { setRoot(chosen); setError(""); setMessage(""); setManual(false); }
    } catch (e) {
      if (alive.current) setError(t("projects.feedbackFolderFailed", { error: String((e as Error).message) }));
    } finally {
      if (alive.current) { lock.current = false; setBusy(false); }
    }
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (lock.current || !file || !root || (manual && (!preview.trim() || !render.trim()))) return;
    lock.current = true; setBusy(true); setError(""); setMessage("");
    readSeq.current += 1;
    try {
      if (file.size > MAX_ATTACHMENT_BYTES) throw new Error(t("projects.feedbackTooLarge"));
      const encoded = await fileBytes(file);
      if (!alive.current) return;
      const result = await importProjectFeedback(project.id, {
        work_root: root, feedback_data_b64: encoded,
        ...(manual ? { preview_manifest: preview.trim(), render_manifest: render.trim() } : {}),
      });
      if (!alive.current) return;
      if (!result.ok || result.project_id !== project.id) {
        if (result.rejections?.some((r) => r.code === "manifest_discovery_incomplete")) setManual(true);
        throw new Error(refusal(result));
      }
      setMessage(t(result.status === "accepted:idempotent" ? "projects.feedbackDuplicate" : "projects.feedbackImported"));
      await refresh();
    } catch (e) {
      if (alive.current) setError(String((e as Error).message));
    } finally {
      if (alive.current) { lock.current = false; setBusy(false); setLoading(false); }
    }
  };
  const prepare = async (entry: ProjectFeedbackEntry) => {
    if (lock.current || !onCompose) return;
    if (!root) { setError(t("projects.feedbackSelectRoot")); return; }
    if (manual && (!preview.trim() || !render.trim())) return;
    lock.current = true; setBusy(true); setError(""); setMessage("");
    readSeq.current += 1;
    try {
      const result = await prepareProjectFeedback(project.id, {
        request_id: entry.request_id, feedback_id: entry.feedback_id, work_root: root,
        ...(manual ? { preview_manifest: preview.trim(), render_manifest: render.trim() } : {}),
      });
      if (!alive.current) return;
      if (!result.ok) {
        if (result.rejections?.some((r) => r.code === "manifest_discovery_incomplete")) setManual(true);
        throw new Error(refusal(result));
      }
      if (result.project_id !== project.id || result.request_id !== entry.request_id || result.feedback_id !== entry.feedback_id
          || typeof result.prompt !== "string" || !result.prompt.trim() || result.attachment?.kind !== "text"
          || typeof result.attachment.text !== "string" || [...result.attachment.text].length > MAX_ATTACHMENT_TEXT) {
        throw new Error(t("projects.feedbackPrepareFailed"));
      }
      if (onCompose(result)) onClose();
    } catch (e) {
      if (alive.current) setError(String((e as Error).message));
    } finally {
      if (alive.current) { lock.current = false; setBusy(false); setLoading(false); }
    }
  };
  return createPortal(<div className="fixed inset-0 z-40 flex items-center justify-center p-6" data-testid="project-feedback-modal">
    <div className="absolute inset-0 bg-black/30" aria-hidden="true" onClick={onClose} />
    <div ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby={titleId} className="relative flex min-w-0 max-h-[calc(100dvh-3rem)] w-[560px] max-w-full flex-col rounded-2xl border border-line bg-panel text-ink shadow-2xl">
    <div className="flex shrink-0 items-start justify-between gap-3 border-b border-line px-5 py-4">
      <h3 id={titleId} className="min-w-0 break-words text-body font-semibold">{t("projects.feedbackTitle", { title: project.title })}</h3>
      <button ref={closeRef} type="button" className={button} onClick={onClose}>{t("projects.feedbackClose")}</button>
    </div>
    <div className="min-h-0 min-w-0 space-y-3 overflow-x-hidden overflow-y-auto px-5 py-4">
    <form onSubmit={submit} className="min-w-0 space-y-2">
      <fieldset disabled={busy} className="min-w-0 space-y-2">
        <legend className="text-caption text-muted">{t("projects.feedbackRoot")}</legend>
        <div className="flex flex-wrap gap-2">
          <button type="button" className={button} disabled={!project.workspace} onClick={() => { setRoot(project.workspace); setManual(false); setError(""); setMessage(""); }}>{t("projects.feedbackUseProject")}</button>
          <button type="button" className={button} onClick={() => void pickRoot()}>{t("projects.feedbackChooseRoot")}</button>
        </div>
        <p className="min-w-0 truncate text-caption text-muted" title={root || undefined}>{root || t("projects.feedbackRootHint")}</p>
        <label className="block space-y-1 text-caption">{t("projects.feedbackFile")}
          <input className="block w-full text-caption" type="file" name="feedback-file" accept=".json,application/json" onChange={(e) => { setFile(e.target.files?.[0] || null); setError(""); setMessage(""); }} />
        </label>
        {manual && <div className="space-y-2">
          <p className="text-caption text-muted">{t("projects.feedbackManifestHint")}</p>
          <label className="block text-caption">{t("projects.feedbackPreview")}<input name="preview-manifest" autoComplete="off" className={input} value={preview} onChange={(e) => setPreview(e.target.value)} required /></label>
          <label className="block text-caption">{t("projects.feedbackRender")}<input name="render-manifest" autoComplete="off" className={input} value={render} onChange={(e) => setRender(e.target.value)} required /></label>
        </div>}
        <button type="submit" className={button} disabled={!file || !root || busy || (manual && (!preview.trim() || !render.trim()))} aria-busy={busy}>
          {busy && <span aria-hidden="true" className="mr-1 inline-block animate-spin motion-reduce:animate-none">◌</span>}{t("projects.feedbackImport")}
        </button>
      </fieldset>
    </form>
    {error && <p ref={errorRef} tabIndex={-1} role="alert" className="break-words text-caption text-warnInk">{error}</p>}
    <p role="status" aria-live="polite" className="text-caption">{message}</p>
    <div className="flex items-center justify-between gap-2">
      <h4 className="text-caption font-semibold">{t("projects.feedbackPending", { count: pending.length })}</h4>
      <button type="button" className={button} disabled={busy || loading} onClick={() => { setError(""); void refresh(); }}>{t("projects.feedbackRefresh")}</button>
    </div>
    {loading ? <p className="text-caption text-muted">{t("projects.feedbackLoading")}</p> : !error && pending.length === 0 && <p className="text-caption text-muted">{t("projects.feedbackEmpty")}</p>}
    <ul className="space-y-2">{pending.slice(page * 20, page * 20 + 20).map((entry) => <li key={`${entry.request_id}:${entry.feedback_id}`} className="space-y-1 border-t border-line pt-2 text-caption">
      <p className="whitespace-pre-wrap break-words text-body">{entry.text}</p>
      <p className="break-all text-muted">{t(entry.target.kind === "artboard" ? "projects.feedbackArtboard" : entry.target.kind === "region" ? "projects.feedbackRegion" : "projects.feedbackPage")} · {entry.unit_id}</p>
      {onCompose && <button type="button" className={button} disabled={busy || (manual && (!preview.trim() || !render.trim()))} onClick={() => void prepare(entry)}>{t("projects.feedbackPrepare")}</button>}
      <details className="text-muted"><summary className="cursor-pointer min-h-6">{t("projects.feedbackVersion")}</summary><p className="break-all">{entry.base_version_id}</p><p className="break-all">{entry.artifact_id}</p><p className="break-all">{entry.received_receipt_sha256}</p></details>
    </li>)}</ul>
    {pending.length > 20 && <div className="flex gap-2"><button className={button} disabled={page === 0} onClick={() => setPage(page - 1)}>{t("projects.feedbackPrevious")}</button><button className={button} disabled={(page + 1) * 20 >= pending.length} onClick={() => setPage(page + 1)}>{t("projects.feedbackNext")}</button></div>}
    </div>
    </div>
  </div>, document.body);
}
