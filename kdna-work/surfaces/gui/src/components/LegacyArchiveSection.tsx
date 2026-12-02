import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  closeLegacyArchive, getLegacyArchiveConversation, getLegacyArchiveStatus, openLegacyArchive,
  type LegacyArchiveConversation, type LegacyArchiveStatus, type LegacyArchiveView,
} from "../api";
import { legacyArchiveCopy } from "../locales/legacyArchive";

export function LegacyArchiveSection() {
  const { i18n, t } = useTranslation();
  const copy = legacyArchiveCopy(i18n.language || "en");
  const handle = useRef<string | null>(null);
  const mounted = useRef(false);
  const [status, setStatus] = useState<LegacyArchiveStatus | null>(null);
  const [statusError, setStatusError] = useState(false);
  const [pending, setPending] = useState<"open" | "close" | null>(null);
  const [archiveError, setArchiveError] = useState<"open" | "close" | null>(null);
  const [archive, setArchive] = useState<LegacyArchiveView | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [conversation, setConversation] = useState<LegacyArchiveConversation | null>(null);
  const [readError, setReadError] = useState(false);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (handle.current) void closeLegacyArchive(handle.current).catch(() => {});
      handle.current = null;
    };
  }, []);

  useEffect(() => {
    let current = true;
    setStatusError(false);
    void getLegacyArchiveStatus().then((value) => {
      if (current) setStatus(value);
    }, () => {
      if (current) setStatusError(true);
    });
    return () => { current = false; };
  }, [retry]);

  useEffect(() => {
    if (!archive || !selected) return;
    let current = true;
    void getLegacyArchiveConversation(archive.handle, selected).then((value) => {
      if (current) setConversation(value);
    }, () => {
      if (current) setReadError(true);
    });
    return () => { current = false; };
  }, [archive, selected]);

  const open = async () => {
    setPending("open");
    setArchiveError(null);
    try {
      const next = await openLegacyArchive();
      if (!mounted.current) {
        await closeLegacyArchive(next.handle);
        return;
      }
      handle.current = next.handle;
      setArchive(next);
    } catch {
      if (mounted.current) setArchiveError("open");
    } finally {
      if (mounted.current) setPending(null);
    }
  };

  const select = (id: string | null) => {
    setConversation(null);
    setReadError(false);
    setSelected(id);
  };

  const exit = async () => {
    select(null);
    setArchive(null);
    setArchiveError(null);
    if (!handle.current) return;
    const previous = handle.current;
    setPending("close");
    try {
      await closeLegacyArchive(previous);
      if (handle.current === previous) handle.current = null;
    } catch {
      if (mounted.current) setArchiveError("close");
    } finally {
      if (mounted.current) setPending(null);
    }
  };

  return (
    <section className="mt-6">
      <h2 className="mb-t2 text-body font-semibold">{copy.title}</h2>
      {statusError && <p role="alert" className="text-caption text-muted">
        {copy.statusError} <button type="button" onClick={() => setRetry((attempt) => attempt + 1)}>{t("common.retry")}</button>
      </p>}
      {!status && !statusError && <p role="status" className="text-caption text-muted">{copy.readStatus}</p>}
      {status && (
        <dl className="grid gap-t2 text-caption text-muted break-words">
          <div><dt className="text-ink">{copy.current}</dt><dd>{status.active_path}</dd></div>
          <div><dt className="text-ink">{copy.legacy}</dt><dd>{status.legacy_path}</dd></div>
          <div><dt className="text-ink">{copy.files}</dt>
            <dd>{status.legacy_files.available ? copy.foundFiles : copy.noFiles} · {status.legacy_files.path}</dd></div>
          <div><dt className="text-ink">{copy.assets}</dt>
            <dd>{status.local_assets.available ? copy.foundAssets : copy.noAssets} · {status.local_assets.path}</dd></div>
        </dl>
      )}
      {!archive && status && <p className="my-t2 text-caption text-muted">{copy[status.state]}</p>}
      {archiveError && <p role="alert" className="text-caption text-muted">{archiveError === "open" ? copy.openError : copy.closeError}</p>}
      {!archive && status?.state === "available" && (
        <button type="button" className="rounded-tok border border-line px-t3 py-t2 text-caption text-ink"
          onClick={() => void open()} disabled={pending !== null}>
          {pending === "open" ? copy.opening : copy.open}
        </button>
      )}
      {archive && (
        <div className="mt-t3 rounded-tok border border-line p-t3">
          <div className="mb-t2 flex flex-wrap items-center justify-between gap-t2">
            <h3 className="text-caption text-ink">{copy.archiveLabel}</h3>
            <button type="button" className="text-caption" onClick={() => void exit()}>{copy.returnCurrent}</button>
          </div>
          {selected ? (
            <>
              <button type="button" className="mb-t2 text-caption" onClick={() => select(null)}>{copy.backToList}</button>
              {readError && <p role="alert" className="text-caption text-muted">{copy.readError}</p>}
              {!conversation && !readError && <p role="status" className="text-caption text-muted">{copy.reading}</p>}
              {conversation && (
                <article>
                  <h4 className="mb-t2 text-body text-ink">{conversation.title}</h4>
                  {conversation.messages.length ? (
                    <ol className="space-y-t2">
                      {conversation.messages.map((message, index) => (
                        <li key={index} className="rounded-tok border border-line p-t2">
                          <p className="text-caption text-muted">{copy[message.role]}</p>
                          <p className="whitespace-pre-wrap break-words text-body text-ink">{message.text}</p>
                        </li>
                      ))}
                    </ol>
                  ) : <p className="text-caption text-muted">{copy.emptyConversation}</p>}
                </article>
              )}
            </>
          ) : archive.sessions.length ? (
            <ul className="space-y-t1">
              {archive.sessions.map(({ id, title }) => (
                <li key={id}>
                  <button type="button" className="w-full rounded-tok p-t2 text-left text-body text-ink hover:bg-paper-sunk"
                    onClick={() => select(id)}>{title}</button>
                </li>
              ))}
            </ul>
          ) : <p className="text-caption text-muted">{copy.emptyList}</p>}
        </div>
      )}
    </section>
  );
}
