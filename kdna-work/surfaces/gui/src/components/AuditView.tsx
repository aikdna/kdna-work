import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { getAudit, type AuditEvent } from "../api";
import { engineReason } from "./ApprovalCard";
import { PanelHead } from "./IntegrationsView";
import { PageShell } from "./PageShell";
import { AsyncBlock, type AsyncState } from "./AsyncState";

// Activity — connector/browser tool history, restructured onto the IntegrationsView page shell
// (centered panel + PanelHead + cards), replacing the legacy `page-view` layout. Read-only:
// filterable, with sanitized arguments. Async states ride the shared three-piece set
// (AsyncState.tsx): a failed fetch renders an honest error with retry, never a fake empty.
const CARD = "rounded-tokcard border border-line bg-panel";
const INPUT = "px-3 py-t2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent";
const BTN_ACCENT = "text-caption px-3 py-t2 rounded-tok bg-accent text-white shrink-0";

type Async<T> = { state: AsyncState; data: T };
const pending = <T,>(): Async<T> => ({ state: "loading", data: undefined as T });

export function AuditView() {
  const { t } = useTranslation();
  const [events, setEvents] = useState<Async<AuditEvent[]>>(pending());
  const [sessionFilter, setSessionFilter] = useState("");
  const [connectorFilter, setConnectorFilter] = useState("");
  const [toolFilter, setToolFilter] = useState("");
  // Filters apply on the explicit Filter click, not per keystroke — the loader
  // reads this settled copy so typing never triggers a fetch.
  const [applied, setApplied] = useState({ session: "", connector: "", tool: "" });

  const load = useCallback(() => {
    setEvents(pending());
    getAudit({
      limit: 150,
      session_id: applied.session.trim() || undefined,
      connector: applied.connector.trim() || undefined,
      tool: applied.tool.trim() || undefined,
    })
      .then((r) => setEvents({ state: r.length ? "ready" : "empty", data: r }))
      .catch(() => setEvents({ state: "error", data: [] }));
  }, [applied]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <PageShell fill>
      <PanelHead
        title={t("shell.activity")}
        sub={t("audit.sub")}
      />

      <div className="flex items-center gap-2 flex-wrap mb-4">
        <input className={INPUT} aria-label={t("audit.sessionId")} placeholder={t("audit.sessionId")} value={sessionFilter} onChange={(e) => setSessionFilter(e.target.value)} />
        <input className={INPUT} aria-label={t("audit.connector")} placeholder={t("audit.connector")} value={connectorFilter} onChange={(e) => setConnectorFilter(e.target.value)} />
        <input className={INPUT} aria-label={t("audit.tool")} placeholder={t("audit.tool")} value={toolFilter} onChange={(e) => setToolFilter(e.target.value)} />
        <button
          className={BTN_ACCENT}
          onClick={() =>
            setApplied({ session: sessionFilter, connector: connectorFilter, tool: toolFilter })
          }
        >
          {t("audit.filter")}
        </button>
      </div>

      {events.state === "empty" ? (
        <div className="page-empty-stage">
          <div className="page-empty-stage-body">
            <AsyncBlock
              state={events.state}
              emptyText={t("audit.empty")}
              onRetry={load}
              testId="audit"
            >
              <div />
            </AsyncBlock>
          </div>
        </div>
      ) : (
        <AsyncBlock
          state={events.state}
          emptyText={t("audit.empty")}
          onRetry={load}
          testId="audit"
        >
          <div className="space-y-2">
            {(events.data ?? []).map((ev) => (
              <AuditRow ev={ev} key={ev.id} />
            ))}
          </div>
        </AsyncBlock>
      )}
    </PageShell>
  );
}

function AuditRow({ ev }: { ev: AuditEvent }) {
  const { t } = useTranslation();
  // Only recorded, known values have labels. Unknown engine/provider values stay verbatim.
  const eventLabel = (value: string) => value ? t(`audit.eventLabel.${value}`, { defaultValue: value }) : "";
  const reason = ev.stage === "review_breaker" && ["paused", "resumed", "human_decision"].includes(ev.reason)
    ? eventLabel(ev.reason) : engineReason(ev.reason);
  return (
    <div className={CARD + " p-t4"}>
      <div className="flex items-center gap-2 flex-wrap">
        <span className="font-mono text-caption font-medium text-ink">{ev.tool}</span>
        <span className="text-caption text-faint">
          {ev.connector || t("audit.tool")} · {eventLabel(ev.stage || ev.status) || t("audit.eventFallback")} · {ev.timestamp}
        </span>
      </div>
      <details className="subpage-disclosure"><summary>{t("audit.details")}</summary>
      <div className="text-caption text-muted mt-t1">
        {t("audit.sessionPrefix")} {ev.session_id || "-"} {ev.approval ? `· ${eventLabel(ev.approval)}` : ""} {ev.status ? `· ${eventLabel(ev.status)}` : ""}
      </div>
      {ev.resource && <div className="text-caption text-faint mt-t1">{t("audit.resourcePrefix")}{ev.resource}</div>}
      {ev.args && Object.keys(ev.args).length > 0 && (
        <div className="font-mono text-caption text-muted mt-t2 break-words">{formatAuditArgs(ev.args)}</div>
      )}
      </details>
      {(ev.reason || ev.result_preview) && (
        // The engine writes diagnostic English into the audit row's `reason` (e.g.
        // `permissions.py:408` "new project scope needs your approval", `project_authority.py:81`
        // "project external action requires confirmation"). The approval card already renders
        // these through `engineReason()`; the audit row must speak the same dialect instead of
        // showing the raw engine sentence. Unmapped reasons stay verbatim (same policy as the card).
        <div className="text-caption text-faint mt-1">{ev.reason ? reason : ev.result_preview}</div>
      )}
    </div>
  );
}

function formatAuditArgs(args: Record<string, any>) {
  return Object.entries(args)
    .map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`)
    .join("  ");
}
