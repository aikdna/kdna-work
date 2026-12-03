import { useState } from "react";
import { useTranslation } from "react-i18next";
import { type CloudStatus, type Connector, type SlackStatus } from "../../api";
import { ConnectorBadge } from "../../connectors/ConnectorIcon";
import { AddConnectionModal } from "./AddConnectionModal";
import { CHIP_OK, CHIP_OFF, CHIP_WARN, GRP, GRP_H, FOOT, PILL_QUIET, ROW } from "./ui";

// The Connectors LIST (UX-DECISIONS §21): connected first in their own inset group —
// rows navigate to the connector's detail subpage; problems surface as a chip in the
// list, never one click deep. Available connectors below with a Connect pill.

const AVAILABLE_FOLD = 8; // rows shown before "show all"

export function ConnectorsList({
  connectors,
  cloud,
  slack,
  onOpen,
  onChanged,
}: {
  connectors: Connector[];
  cloud: CloudStatus | null;
  slack: SlackStatus | null;
  onOpen: (name: string) => void;
  onChanged: () => void;
}) {
  const { t } = useTranslation();
  const [filter, setFilter] = useState("");
  const [showAll, setShowAll] = useState(false);
  const [connecting, setConnecting] = useState<string | null>(null);

  const q = filter.trim().toLowerCase();
  const match = (c: Connector) => !q || c.title.toLowerCase().includes(q) || c.name.includes(q);
  const connected = connectors.filter((c) => c.connected && match(c));
  const available = connectors.filter(
    (c) =>
      !c.connected &&
      c.available === true &&
      !(cloud === null && c.managed && !c.mcp && !(c.fields?.length) && c.auth !== "none") &&
      match(c),
  );
  const shown = showAll || q ? available : available.slice(0, AVAILABLE_FOLD);
  const connectingC = connecting ? connectors.find((c) => c.name === connecting) : null;

  return (
    <div>
      <div className="flex items-center justify-end mb-4">
        <input
          aria-label={t("shell.search")} placeholder={t("shell.search")}
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          className="w-44 px-3.5 py-1.5 rounded-full border border-line bg-panel text-[13px] outline-none focus:border-accent"
        />
      </div>

      {/* No cloud strip here anymore (§26): the sidebar's account row is the permanent
          sign-in home, and the connect modals keep their inline sign-in panes. */}
      {connected.length > 0 && (
        <>
          <div className={GRP_H + " !mt-0"}>{t("conn.connected", { count: connected.length })}</div>
          <div className={GRP}>
            {connected.map((c) => (
              <button
                key={c.name}
                data-testid={`connector-${c.name}`}
                className={ROW + " w-full text-left hover:bg-paper/60"}
                onClick={() => onOpen(c.name)}
              >
                <ConnectorBadge connector={c} size={34} title={c.title} />
                <span className="min-w-0 flex-1">
                  <span className="font-medium text-[13.5px]">{c.title}</span>
                  <span className="block text-[12px] text-muted">{statusLine(t, c)}</span>
                </span>
                {healthChip(t, c, slack)}
                <span className="text-faint text-[15px] shrink-0">›</span>
              </button>
            ))}
          </div>
        </>
      )}

      <div className={GRP_H}>{t("conn.available")}</div>
      <div className={GRP}>
        {shown.map((c) => (
          /* The row navigates to the pre-connect detail page (§38); the pill
             stays the fast path straight into the modal. */
          <div key={c.name} className={ROW + " hover:bg-paper/60"}>
            <button data-testid={`connector-${c.name}`} className="min-w-0 flex flex-1 items-center gap-3.5 text-left" onClick={() => onOpen(c.name)}>
              <ConnectorBadge connector={c} size={34} title={c.title} />
              <span className="min-w-0 flex-1">
                <span className="font-medium text-[13.5px]">{c.title}</span>
                  <span className="block text-[12px] text-muted truncate">
                    {c.inbound_status === "unavailable"
                      ? t("channels.reason.inbound_unavailable")
                      : t(`conn.desc.${c.name}`, { defaultValue: c.blurb })}
                  </span>
              </span>
            </button>
            <button className={PILL_QUIET} aria-label={`${t("conn.connect")} ${c.title}`} onClick={event => {event.currentTarget.focus({preventScroll:true});setConnecting(c.name);}}>{t("conn.connect")}</button>
          </div>
        ))}
        {shown.length === 0 && (
          <div className={ROW + " text-[12.5px] text-muted"}>{t("conn.noMatch")}</div>
        )}
      </div>
      {!showAll && !q && available.length > AVAILABLE_FOLD && (
        <div className={FOOT}>
          {t("conn.more", { count: available.length - AVAILABLE_FOLD })}{" "}
          <button className="text-muted hover:text-ink" onClick={() => setShowAll(true)}>
            {t("conn.showAll")}
          </button>
        </div>
      )}

      {connectingC && (
        <AddConnectionModal
          c={connectingC}
          cloud={cloud}
          onClose={() => setConnecting(null)}
          onChanged={onChanged}
        />
      )}
    </div>
  );
}

function statusLine(t: (k: string, o?: Record<string, unknown>) => string, c: Connector): string {
  if (c.name === "slack" && c.mode === "relay") {
    const n = c.workspaces?.length ?? 0;
    return t("conn.slackRelay", { count: n });
  }
  if ((c.accounts?.length ?? 0) > 1) return t("conn.accountCount", { count: c.accounts!.length });
  if ((c.portals?.length ?? 0) > 1) return t("conn.portalCount", { count: c.portals!.length });
  if (c.auth === "none") return t("conn.builtIn");
  return c.account || t("conn.connectedShort");
}

function healthChip(t: (k: string) => string, c: Connector, slack: SlackStatus | null) {
  if (c.inbound_status === "unavailable") return <span className={CHIP_OFF}>{t("channels.inboundUnavailable")}</span>;
  if (c.inbound_status === "not_listening") return <span className={CHIP_OFF}>{t("channels.inboundNotListening")}</span>;
  // Slack relay gets a LIVE chip from /v1/connectors/slack/status — problems
  // surface in the list, never one click deep. Named honestly per layer; we
  // never claim "Slack↔cloud down" (the desktop can't see that leg).
  if (c.name === "slack" && c.mode === "relay" && slack) {
    if (!slack.signed_in) return <span className={CHIP_WARN}>{t("conn.signInNeeded")}</span>;
    if (slack.relay.state === "offline") return <span className={CHIP_OFF}>{t("conn.offline")}</span>;
    if (slack.relay.state === "reconnecting")
      return <span className={CHIP_WARN}>{t("conn.reconnecting")}</span>;
    if (Object.values(slack.teams).some((t) => !t.token_ok))
      return <span className={CHIP_WARN}>{t("conn.tokenWarn")}</span>;
    return <span className={CHIP_OK}>{t("conn.live")}</span>;
  }
  if (c.two_way && c.connected) return <span className={CHIP_OK}>{t("conn.live")}</span>;
  return <span className={CHIP_OK}>{t("conn.ready")}</span>;
}

