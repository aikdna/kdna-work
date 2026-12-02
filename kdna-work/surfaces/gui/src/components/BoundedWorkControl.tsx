import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  announceInboxChanged, getProjectBoundedWork, getSessionBoundedWork,
  grantSessionBoundedWork, INBOX_CHANGED, isProjectEmployeeSession, revokeSessionBoundedWork,
  type BoundedWorkSnapshot,
} from "../api";

const BUTTON = "min-h-11 px-2.5 text-caption rounded-lg border border-line bg-paper hover:border-lineStrong focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50 disabled:cursor-not-allowed";
const workIdentity = (row: BoundedWorkSnapshot | null) => {
  const work = row?.bounded_work || row?.offer;
  return work ? `${work.attempt_id}:${work.context_id}:${row?.offer?.prompt_id || ""}` : "";
};

// A pending prompt is the only entrance that offers a new grant. The other two
// entrances show the same live scope and let its owner stop and revoke it.
export function BoundedWorkControl({ sessionId, promptId, initialSnapshot, initialUnconfirmed = false }: {
  sessionId: string; promptId?: string; initialSnapshot?: BoundedWorkSnapshot; initialUnconfirmed?: boolean;
}) {
  if (!isProjectEmployeeSession(sessionId)) return null;
  return <BoundedWorkBody key={`${sessionId}:${promptId || ""}:${initialUnconfirmed}:${initialSnapshot ? workIdentity(initialSnapshot) : ""}`}
    sessionId={sessionId} promptId={promptId} initialSnapshot={initialSnapshot} initialUnconfirmed={initialUnconfirmed} />;
}

function BoundedWorkBody({ sessionId, promptId, initialSnapshot, initialUnconfirmed }: {
  sessionId: string; promptId?: string; initialSnapshot?: BoundedWorkSnapshot; initialUnconfirmed: boolean;
}) {
  const { t, i18n } = useTranslation();
  const [snapshot, setSnapshot] = useState<BoundedWorkSnapshot | null>(initialSnapshot || null);
  const [loading, setLoading] = useState(!initialSnapshot);
  const [saving, setSaving] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [confirmRevoke, setConfirmRevoke] = useState(false);
  const [error, setError] = useState(initialUnconfirmed);
  const [notice, setNotice] = useState("");
  const [expired, setExpired] = useState(false);
  const alive = useRef(false);
  const revision = useRef(0);
  const mutation = useRef(false);
  const current = useRef(snapshot);
  const feedback = useRef<HTMLParagraphElement>(null);
  current.current = snapshot;
  const update = useCallback((row: BoundedWorkSnapshot) => {
    if (workIdentity(current.current) !== workIdentity(row)) { setExpanded(false); setConfirmRevoke(false); setNotice(""); }
    current.current = row; setSnapshot(row);
  }, []);
  const refresh = useCallback(async () => {
    if (mutation.current) return;
    const ticket = ++revision.current;
    setLoading(true); setError(false); setNotice("");
    try {
      const row = await getSessionBoundedWork(sessionId);
      if (alive.current && ticket === revision.current) update(row);
    } catch {
      if (alive.current && ticket === revision.current) setError(true);
    } finally {
      if (alive.current && ticket === revision.current) setLoading(false);
    }
  }, [sessionId, update]);
  useEffect(() => {
    alive.current = true;
    if (!initialSnapshot) void refresh();
    const reload = () => void refresh();
    window.addEventListener("focus", reload); window.addEventListener(INBOX_CHANGED, reload);
    return () => { alive.current = false; ++revision.current; window.removeEventListener("focus", reload); window.removeEventListener(INBOX_CHANGED, reload); };
    // A changed initial source is keyed above; no old request can update it.
  }, [refresh, initialSnapshot]);

  const offer = snapshot?.offer;
  const work = snapshot?.bounded_work;
  useEffect(() => {
    const remaining = work ? work.contract.expires_at * 1000 - Date.now() : 0;
    setExpired(!!work && remaining <= 0);
    if (!work || remaining <= 0) return;
    const timer = window.setTimeout(() => setExpired(true), Math.min(remaining, 2147483647));
    return () => window.clearTimeout(timer);
  }, [work]);
  const matchingPrompt = !!(promptId && offer?.prompt_id === promptId);
  const grant = async () => {
    if (!offer || !matchingPrompt || mutation.current || error || loading) return;
    mutation.current = true;
    const ticket = ++revision.current;
    setSaving(true); setError(false); setNotice("");
    try {
      const row = await grantSessionBoundedWork(sessionId, offer);
      if (!alive.current || ticket !== revision.current) return;
      update(row);
      setNotice(!row.bounded_work?.active ? "ended" : row.approval_resolved ? "granted" : "separate");
      announceInboxChanged();
    } catch {
      if (alive.current && ticket === revision.current) setError(true);
    } finally {
      mutation.current = false;
      if (alive.current && ticket === revision.current) { setSaving(false); queueMicrotask(() => feedback.current?.focus()); }
    }
  };
  const revoke = async () => {
    if (!work || mutation.current || loading) return;
    mutation.current = true;
    const ticket = ++revision.current;
    setSaving(true); setError(false); setNotice("");
    try {
      const row = await revokeSessionBoundedWork(sessionId, work.attempt_id, work.context_id);
      if (!alive.current || ticket !== revision.current) return;
      update(row); setConfirmRevoke(false); setNotice("revoked"); announceInboxChanged();
    } catch {
      if (alive.current && ticket === revision.current) setError(true);
    } finally {
      mutation.current = false;
      if (alive.current && ticket === revision.current) { setSaving(false); queueMicrotask(() => feedback.current?.focus()); }
    }
  };
  const scope = work || (matchingPrompt ? offer : null);
  const root = work?.contract.root || (matchingPrompt ? offer?.root : "");
  const classes = work?.contract.action_classes || offer?.action_classes || [];
  const showScope = !!work || expanded;
  if (snapshot?.reason === "assistant_project_execution_not_enabled") return null;
  if (promptId && !work && !expanded) {
    if (!error && !loading && !notice && snapshot?.reason === "pending_action_requires_separate_approval") return null;
    return <section className="min-w-0 space-y-2 mt-2" aria-label={t("boundedWork.title")} data-testid="bounded-work-control">
      {loading && <p role="status" className="text-caption text-muted">{t("boundedWork.loading")}</p>}
      {(error || notice) && <p ref={feedback} tabIndex={-1} role={error ? "alert" : "status"} className="text-caption text-ink break-words focus-visible:outline focus-visible:outline-accent">{t(error ? "boundedWork.failed" : `boundedWork.${notice}`)}</p>}
      {!loading && !error && !notice && !matchingPrompt && <p className="text-caption text-muted">{t("boundedWork.unavailable")}</p>}
      {matchingPrompt && !error && !loading && <button type="button" className={BUTTON} aria-expanded={false} onClick={() => setExpanded(true)}>{t("boundedWork.viewScope")}</button>}
      {!loading && (error || (!matchingPrompt && !notice)) && <button type="button" className={BUTTON} disabled={saving} onClick={() => void refresh()}>{t("boundedWork.refresh")}</button>}
    </section>;
  }

  return <section className="min-w-0 space-y-2 border-t border-line pt-3 mt-3" aria-label={t("boundedWork.title")} data-testid="bounded-work-control">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-caption font-semibold text-ink">{t("boundedWork.title")}</h3>
      <button type="button" className={BUTTON} disabled={saving || loading} onClick={() => void refresh()}>{t("boundedWork.refresh")}</button>
    </div>
    {loading && <p role="status" className="text-caption text-muted">{t("boundedWork.loading")}</p>}
    {saving && <p role="status" className="text-caption text-muted">{t("boundedWork.saving")}</p>}
    {(error || notice) && <p ref={feedback} tabIndex={-1} role={error ? "alert" : "status"} className="text-caption text-ink break-words focus-visible:outline focus-visible:outline-accent">{t(error ? "boundedWork.failed" : `boundedWork.${notice}`)}</p>}
    {!loading && !error && !promptId && snapshot && !work && <p className="text-caption text-muted">{t("boundedWork.notGranted")}</p>}
    {matchingPrompt && !work && <button type="button" className={BUTTON} aria-expanded={expanded} disabled={saving || loading || error} onClick={() => setExpanded((value) => !value)}>{t("boundedWork.hideScope")}</button>}
    {showScope && scope && <>
      {work && <p className="text-caption font-medium" role="status">{(loading || error) && <>{t("boundedWork.lastConfirmed")} · </>}{t(work.active && !expired && work.contract.expires_at * 1000 > Date.now() ? "boundedWork.active" : "boundedWork.inactive")}</p>}
      <dl className="project-home-settings text-caption">
        <dt>{t("boundedWork.work")}</dt><dd className="break-words">{scope.work_title}</dd>
        <dt>{t("boundedWork.person")}</dt><dd className="break-words">{scope.member_name}</dd>
        <dt>{t("boundedWork.folder")}</dt><dd className="break-all">{root}</dd>
      </dl>
      <p className="text-caption text-muted">{t("boundedWork.duration")}</p>
      {work && <p className="text-caption text-muted">{t("boundedWork.expires", { time: new Date(work.contract.expires_at * 1000).toLocaleString(i18n.language) })}</p>}
      <ul className="space-y-1 text-caption text-ink">
        {classes.some((entry) => ["read", "compute", "check"].includes(entry)) && <li>{t("boundedWork.read")}</li>}
        {classes.includes("write") && <li>{t("boundedWork.write")}</li>}
        {classes.includes("small_edit") && <li>{t("boundedWork.edit")}</li>}
      </ul>
      <p className="text-caption text-muted">{t("boundedWork.exceptions")}</p>
      {matchingPrompt && !work && <button type="button" className={BUTTON + " font-semibold"} disabled={saving || loading || error} onClick={() => void grant()}>{t("boundedWork.grant")}</button>}
      {work && (confirmRevoke ? <div className="space-y-2">
        <p className="text-caption text-warnInk">{t("boundedWork.confirmRevoke")}</p>
        <div className="flex flex-wrap gap-2">
          <button type="button" className={BUTTON} disabled={saving || loading} onClick={() => void revoke()}>{t("boundedWork.confirmStop")}</button>
          <button type="button" className={BUTTON} disabled={saving} onClick={() => setConfirmRevoke(false)}>{t("boundedWork.cancel")}</button>
        </div>
      </div> : <button type="button" className={BUTTON} disabled={saving || loading} onClick={() => setConfirmRevoke(true)}>{t("boundedWork.revoke")}</button>)}
    </>}
  </section>;
}

export function ProjectBoundedWorkControl({ projectId }: { projectId: string }) {
  return <ProjectBoundedWorkBody key={projectId} projectId={projectId} />;
}
function ProjectBoundedWorkBody({ projectId }: { projectId: string }) {
  const { t } = useTranslation();
  const [rows, setRows] = useState<BoundedWorkSnapshot[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const alive = useRef(false), revision = useRef(0);
  const refresh = useCallback(async () => {
    const ticket = ++revision.current; setLoading(true); setError(false);
    try {
      const result = await getProjectBoundedWork(projectId);
      if (alive.current && ticket === revision.current) setRows(result.rows);
    } catch {
      if (alive.current && ticket === revision.current) setError(true);
    } finally { if (alive.current && ticket === revision.current) setLoading(false); }
  }, [projectId]);
  useEffect(() => {
    alive.current = true; void refresh();
    const reload = () => void refresh();
    window.addEventListener("focus", reload); window.addEventListener(INBOX_CHANGED, reload);
    return () => { alive.current = false; ++revision.current; window.removeEventListener("focus", reload); window.removeEventListener(INBOX_CHANGED, reload); };
  }, [refresh]);
  return <section className="min-w-0 space-y-2" aria-label={t("boundedWork.projectTitle")} data-testid="project-bounded-work">
    <div className="flex flex-wrap items-center justify-between gap-2"><h2>{t("boundedWork.projectTitle")}</h2>
      <button type="button" className={BUTTON} disabled={loading} onClick={() => void refresh()}>{t("boundedWork.refresh")}</button></div>
    {loading && <p role="status" className="text-caption text-muted">{t("boundedWork.loading")}</p>}
    {error && <p role="alert" className="text-caption text-ink">{t("boundedWork.failed")}</p>}
    {!loading && !error && rows?.length === 0 && <p className="text-caption text-muted">{t("boundedWork.projectEmpty")}</p>}
    {!loading && rows?.map((row) => <BoundedWorkControl key={row.session_id} sessionId={row.session_id} initialSnapshot={row} initialUnconfirmed={error} />)}
  </section>;
}
