import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { getSessionGrants, revokeSessionGrant, SessionGrantsError, type SessionGrantSnapshot } from "../api";
import { BoundedWorkControl } from "./BoundedWorkControl";

const BUTTON = "min-h-11 px-2.5 text-caption rounded-lg border border-line bg-paper hover:border-lineStrong focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50 disabled:cursor-not-allowed";
const PAGE_SIZE = 10;

// Keyed at this boundary as well as in Access: an old request can never own a new session.
export function SessionGrants({ sessionId }: { sessionId: string }) {
  return <SessionGrantsBody key={sessionId} sessionId={sessionId} />;
}

function SessionGrantsBody({ sessionId }: { sessionId: string }) {
  const { t } = useTranslation();
  const translate = useRef(t);
  translate.current = t;
  const [snapshot, setSnapshot] = useState<SessionGrantSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [missing, setMissing] = useState(false);
  const alive = useRef(false);
  const revision = useRef(0);
  const mutation = useRef(false);
  const feedback = useRef<HTMLParagraphElement>(null);
  const focusFeedback = useRef(false);

  const fail = useCallback((cause: unknown) => {
    // R3 语言一致：只把**服务器/产品自己的话**放出来（附在产品句后面）；客户端没有话说时，
    // 就用 `sessionGrants.failed` 本身 —— 绝不显示我们自己造的英文兜底句。
    const notCreated = cause instanceof SessionGrantsError && cause.status === 404;
    const raw = cause instanceof Error ? (cause.message || "").trim() : "";
    setMissing(notCreated);
    setError(notCreated
      ? translate.current("sessionGrants.notCreated")
      : raw ? `${translate.current("sessionGrants.failed")} ${raw}` : translate.current("sessionGrants.failed"));
  }, []);
  const refresh = useCallback(async () => {
    if (mutation.current) return;
    const ticket = ++revision.current;
    setLoading(true);
    setNotice("");
    try {
      const next = await getSessionGrants(sessionId);
      if (!alive.current || ticket !== revision.current) return;
      setSnapshot(next); setError(""); setMissing(false);
    } catch (cause) {
      if (alive.current && ticket === revision.current) fail(cause);
    } finally {
      if (alive.current && ticket === revision.current) setLoading(false);
    }
  }, [sessionId, fail]);
  useEffect(() => {
    alive.current = true;
    void refresh();
    const onFocus = () => { void refresh(); };
    window.addEventListener("focus", onFocus);
    return () => { alive.current = false; ++revision.current; window.removeEventListener("focus", onFocus); };
  }, [refresh]);
  useEffect(() => {
    if (focusFeedback.current && !saving && (error || notice)) {
      feedback.current?.focus();
      focusFeedback.current = false;
    }
  }, [error, notice, saving]);

  const revoke = async (kind: "tool" | "command", value: string) => {
    if (mutation.current || !snapshot || snapshot.running) return;
    mutation.current = true;
    const ticket = ++revision.current; // Invalidate every GET that predates this mutation.
    setSaving(true); setLoading(false); setError(""); setNotice("");
    focusFeedback.current = true;
    try {
      const next = await revokeSessionGrant(sessionId, kind, value);
      if (!alive.current || ticket !== revision.current) return;
      setSnapshot(next); setMissing(false); setNotice(translate.current("sessionGrants.revoked"));
    } catch (cause) {
      if (alive.current && ticket === revision.current) fail(cause);
    } finally {
      mutation.current = false;
      if (alive.current && ticket === revision.current) setSaving(false);
    }
  };

  return (
    <section className="min-w-0 space-y-2 border-t border-line pt-3" aria-label={t("sessionGrants.title")} data-testid="session-grants">
      <BoundedWorkControl sessionId={sessionId} />
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-caption font-semibold text-ink">{t("sessionGrants.title")}</h3>
        <button type="button" className={BUTTON} disabled={saving || loading} onClick={() => void refresh()}>{t("sessionGrants.refresh")}</button>
      </div>
      <p className="text-caption text-muted leading-relaxed">{t("sessionGrants.scope")}</p>
      <p className="text-caption text-muted leading-relaxed">{t("sessionGrants.limits")}</p>
      <p className="text-caption text-muted" role="status">{saving ? t("sessionGrants.saving") : loading ? t("sessionGrants.loading") : t("sessionGrants.snapshot")}</p>
      {(error || notice) && <p ref={feedback} tabIndex={-1} role={error ? "alert" : "status"} className="text-caption text-ink break-words focus-visible:outline focus-visible:outline-accent">
        {error || notice}
      </p>}
      {snapshot?.running && <p className="text-caption text-warnInk">{t("sessionGrants.running")}</p>}
      {snapshot && <>
        <GrantGroup kind="tool" values={snapshot.tools} disabled={saving || snapshot.running || missing} onRevoke={revoke} />
        <GrantGroup kind="command" values={snapshot.commands} disabled={saving || snapshot.running || missing} onRevoke={revoke} />
      </>}
    </section>
  );
}

function GrantGroup({ kind, values, disabled, onRevoke }: {
  kind: "tool" | "command"; values: string[]; disabled: boolean;
  onRevoke: (kind: "tool" | "command", value: string) => void;
}) {
  const { t } = useTranslation();
  const [page, setPage] = useState(0);
  const lastPage = Math.max(0, Math.ceil(values.length / PAGE_SIZE) - 1);
  const current = Math.min(page, lastPage);
  const start = current * PAGE_SIZE;
  const label = t(kind === "tool" ? "sessionGrants.tools" : "sessionGrants.commands");
  return <div className="min-w-0 space-y-1" role="group" aria-label={label}>
    <h4 className="text-caption font-medium text-ink">{label} · {values.length}</h4>
    {values.length === 0 ? <p className="text-caption text-muted">{t("sessionGrants.empty")}</p> :
      <ul className="space-y-2">{values.slice(start, start + PAGE_SIZE).map((value, index) => <li key={`${value}:${index}`} className="min-w-0 border-b border-line pb-2">
        <code className="block whitespace-pre-wrap break-all text-caption text-ink">{value}</code>
        <button type="button" className={`${BUTTON} mt-1`} disabled={disabled} aria-label={t("sessionGrants.revokeLabel", { kind: label, value })} onClick={() => onRevoke(kind, value)}>{t("sessionGrants.revoke")}</button>
      </li>)}</ul>}
    {lastPage > 0 && <div className="flex flex-wrap items-center gap-2">
      <span className="text-caption text-muted">{t("sessionGrants.page", { start: start + 1, end: Math.min(start + PAGE_SIZE, values.length), total: values.length })}</span>
      <button type="button" className={BUTTON} disabled={current === 0} onClick={() => setPage(current - 1)} aria-label={t("sessionGrants.previousLabel", { kind: label })}>{t("sessionGrants.previous")}</button>
      <button type="button" className={BUTTON} disabled={current === lastPage} onClick={() => setPage(current + 1)} aria-label={t("sessionGrants.nextLabel", { kind: label })}>{t("sessionGrants.next")}</button>
    </div>}
  </div>;
}
