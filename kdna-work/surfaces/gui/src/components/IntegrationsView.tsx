import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { getConnectors, CLOUD_CHANGED } from "../api";
import { McpTab } from "./ManageTabs";
import { ConnectorsSection } from "./connectors/ConnectorsSection";
import { Icon } from "./Icon";
import { PageShell, PageTitle } from "./PageShell";

// The Connectors surface (renamed from "Integrations", §26) keeps the left sub-nav, now just
// Connectors · MCP. The old "Messaging routing" tab (and its ⚠ unrouted badge) moved whole to
// Inbox ▸ Configure (§28): inbox-delivery config belongs with the Inbox, and Unrouted is
// "messages that never reached you". The one remaining Activity is the audit log, reached from
// the account menu.
type IntTab = "connectors" | "mcp";

// Fixed sub-nav (UX-DECISIONS §21): connector detail lives as a SUBPAGE under
// Connectors, never as a nav item — the nav must not grow per connector.
const INT_TABS: { key: IntTab; labelKey: string; icon: "plug" | "code" }[] = [
  { key: "connectors", labelKey: "shell.connectors", icon: "plug" },
  { key: "mcp", labelKey: "conn.mcpServers", icon: "code" },
];

export function IntegrationsView() {
  const { t, t: tr } = useTranslation();
  const [tab, setTab] = useState<IntTab>("connectors");
  // Sub-nav count: how many connectors exist. Polled so the badge stays live.
  // STICKY on failure: a failed poll keeps the last known count — it must
  // never snap to 0 (null = never fetched yet, so no badge until then).
  const [connCount, setConnCount] = useState<number | null>(null);

  const loadConnCount = useCallback(() => {
    getConnectors()
      .then((cs) => setConnCount(cs.filter((c) => c.connected || c.available).length))
      .catch(() => {}); // keep the last known count; getConnectors throws on non-2xx
  }, []);

  useEffect(() => {
    loadConnCount();
    const onCloud = () => loadConnCount();
    window.addEventListener(CLOUD_CHANGED, onCloud);
    return () => window.removeEventListener(CLOUD_CHANGED, onCloud);
  }, [loadConnCount]);

  return (
    <PageShell
      width="max-w-4xl"
      subnav={
        <nav className="page-subnav w-[208px] shrink-0 border-r border-line bg-panel/40 px-3 py-4" aria-label={tr("shell.connectors")}>
          <div className="px-2 text-body font-semibold mb-3 flex items-center gap-2">
            <Icon name="plug" size={16} /> {tr("shell.connectors")}
          </div>
          {INT_TABS.map((t) => {
            const active = tab === t.key;
            return (
              <button
                key={t.key}
                className={
                  "w-full text-left px-t3 py-2 rounded-tok text-body flex items-center justify-between " +
                  (active
                    ? "bg-paper text-accent font-medium"
                    : "text-muted hover:bg-paper hover:text-ink")
                }
                onClick={() => setTab(t.key)}
              >
            <span className="flex items-center gap-2 min-w-0">
              <Icon name={t.icon} size={15} /> {tr(t.labelKey)}
            </span>
            {t.key === "connectors" && connCount != null && (
              <span className={"text-caption shrink-0 " + (active ? "text-accent" : "text-faint")}>
                {connCount}
              </span>
            )}
          </button>
        );
      })}
    </nav>
  }
>
      {tab === "connectors" ? (
        <section>
          <ConnectorsSection />
        </section>
      ) : (
        <section>
          <PanelHead
            title={t("conn.mcpServers")}
            sub=""
          />
          <McpTab />
        </section>
      )}
    </PageShell>
  );
}

export function PanelHead({ title, sub, level = "page" }: { title: string; sub: string; level?: "page" | "section" }) {
  return (
    <div className="page-description">
      {level === "section" ? <h2 className="text-body font-semibold">{title}</h2> : <PageTitle>{title}</PageTitle>}
      <p className="text-caption text-muted mt-t1">{sub}</p>
    </div>
  );
}
