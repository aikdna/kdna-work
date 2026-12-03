import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import {
  connectConnector,
  connectManaged,
  connectMcpBacked,
  getConnectors,
  type CloudStatus,
  type Connector,
} from "../../api";
import { ConnectorBadge } from "../../connectors/ConnectorIcon";
import { ConnectSetup } from "../ManageTabs";
import { PILL_ACCENT, PILL_LINE, TAG_ACCENT } from "./ui";
import { usePanelDialog } from "../../usePanelDialog";

function ManagedLocalNotice() {
  const { t } = useTranslation();
  return (
    <div className="space-y-1.5">
      <div
        className="w-full px-3 py-2 rounded-lg border border-line text-muted text-body font-medium text-center"
        data-testid="inline-cloud-sign-in"
      >
        {t("shell.accountPending")}
      </div>
      <div className="text-caption text-faint">{t("shell.accountPendingBlurb")}</div>
    </div>
  );
}

// The ONE place a connection gets added (UX-DECISIONS §21): the detail page's header
// button (or the list's Connect pill) opens this sheet. Connectors with two connect
// modes get a One click | Manual pill switcher; single-mode connectors render their
// existing ConnectSetup directly (Gmail's managed flow skips the modal entirely).

const INPUT =
  "w-full px-3 py-2 rounded-lg border border-line bg-paper text-body text-ink outline-none focus:border-accent";

export function AddConnectionModal({
  c,
  cloud,
  title,
  onClose,
  onChanged,
}: {
  c: Connector;
  cloud: CloudStatus | null;
  title?: string; // e.g. "Add a workspace" — defaults to "Connect {title}"
  onClose: () => void;
  onChanged: () => void;
}) {
  // MCP-backed one-click (§42): local OAuth against the vendor's hosted MCP server —
  // with manual fields alongside (jira, asana) it's a second mode; alone (monday)
  // it IS the connect flow.
  const mcpBacked = !!c.mcp;
  const twoModes =
    c.name === "slack" ||
    c.name === "hubspot" ||
    c.name === "github" ||
    c.name === "notion" ||
    c.name === "attio" ||
    (mcpBacked && c.fields.length > 0);
  const defaultToManual = !mcpBacked && cloud === null;
  const [pane, setPane] = useState<"one" | "manual">(defaultToManual ? "manual" : "one");
  const [manualOpened, setManualOpened] = useState(defaultToManual);
  const { t } = useTranslation();
  const dialog = useRef<HTMLDivElement>(null);
  const dialogId = useId();
  usePanelDialog(dialog, true, dialogId, onClose);

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" data-testid="add-connection-modal">
      <div className="absolute inset-0 bg-black/30" data-panel-backdrop={dialogId} onClick={onClose} />
      <div
        ref={dialog}
        tabIndex={-1}
        className="relative w-[480px] max-w-full max-h-[calc(100dvh-2rem)] overflow-y-auto bg-panel rounded-2xl border border-line shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-label={title || t("connDetail.modalConnectTitle", { title: c.title })}
      >
        <div className="flex items-center gap-3 px-5 pt-5">
          <ConnectorBadge connector={c} size={34} title={c.title} />
          <div className="flex-1 font-semibold text-body tracking-tight">
            {title || t("connDetail.modalConnectTitle", { title: c.title })}
          </div>
          <button className="text-faint hover:text-ink text-body leading-none" onClick={onClose} aria-label={t("common.close")} title={t("common.close")}>
            ×
          </button>
        </div>

        {twoModes ? (
          <>
            <div className="px-5 pt-4">
              <div className="inline-flex rounded-full p-0.5 bg-paper text-caption font-medium">
                {(["one", "manual"] as const).map((p) => (
                  <button
                    key={p}
                    data-testid={`modal-pane-${p}`}
                    className={
                      "px-3.5 py-1 rounded-full " +
                      (pane === p ? "bg-panel shadow-sm text-ink border border-line" : "text-muted")
                    }
                    aria-pressed={pane === p}
                    onClick={() => { setPane(p); if (p === "manual") setManualOpened(true); }}
                  >
                    {p === "one" ? t("connDetail.modalOneClick") : t("connDetail.modalManual")}
                  </button>
                ))}
              </div>
            </div>
            {pane === "one" && (
              mcpBacked ? (
                <McpOneClick c={c} onConnected={() => { onChanged(); onClose(); }} />
              ) : c.name === "hubspot" ? (
                <HubSpotOneClick c={c} cloud={cloud} />
              ) : c.name === "github" ? (
                <GithubOneClick c={c} cloud={cloud} />
              ) : c.name === "slack" ? (
                <SlackOneClick c={c} cloud={cloud} />
              ) : (
                <GenericOneClick c={c} cloud={cloud} />
              )
            )}
            <div hidden={pane !== "manual"}>
            {manualOpened && (c.name === "slack" ? (
              <SlackManual onConnected={() => { onChanged(); onClose(); }} />
            ) : (
              <div className="px-1.5 pb-2">
                <ConnectSetup c={c} cloud={cloud} onConnected={() => { onChanged(); onClose(); }} manualOnly />
              </div>
            ))}
            </div>
          </>
        ) : mcpBacked ? (
          /* MCP-backed with no manual fields (monday): one-click IS the flow. */
          <McpOneClick c={c} onConnected={() => { onChanged(); onClose(); }} />
        ) : (
          <div className="px-1.5 pb-2">
            {/* Existing combined setup (managed button + manual fields) for everything else. */}
            <ConnectSetup c={c} cloud={cloud} onConnected={() => { onChanged(); onClose(); }} />
          </div>
        )}
      </div>
    </div>, document.body
  );
}

// One-click pane for MCP-BACKED connectors (monday, asana, jira — §42): the sidecar
// runs a fully LOCAL OAuth flow against the vendor's hosted MCP server (DCR — no
// client secret, no broker, no OpenWorker sign-in required). Poll until the card
// flips to connected, then close.
function McpOneClick({ c, onConnected }: { c: Connector; onConnected: () => void }) {
  const { t } = useTranslation();
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!waiting) return;
    const t = setInterval(async () => {
      try {
        const list = await getConnectors();
        if (list.find((x) => x.name === c.name)?.connected) onConnected();
      } catch {
        /* keep polling */
      }
    }, 2000);
    return () => clearInterval(t);
  }, [waiting, c.name, onConnected]);
  const go = async () => {
    setError(null);
    const res = await connectMcpBacked(c.name);
    if (res.ok) setWaiting(true);
    else setError(res.error || t("conn.couldNotStart"));
  };
  return (
    <div className="px-5 py-4 space-y-3">
      <p className="text-body text-muted">
        {t("connDetail.modalMcpBody", { title: c.title })}
      </p>
      <button
        className={PILL_ACCENT + " w-full !py-2"}
        data-testid="modal-mcp-one-click"
        onClick={go}
        disabled={waiting}
      >
        {waiting ? t("conn.checkBrowser") : t("connDetail.modalConnectTitle", { title: c.title })}
      </button>
      {error && <div className="text-caption text-danger">{error}</div>}
      <p className="text-caption text-faint text-center flex items-center justify-center gap-1.5">
        <span className={TAG_ACCENT}>{t("connDetail.modalRecommended")}</span>{" "}
        {t("connDetail.modalMcpFoot", { title: c.title })}
      </p>
    </div>
  );
}

// One-click pane for generic managed connectors (Notion, Attio, …): sign in
// with the service in the browser; each consent lands as its own account.
function GenericOneClick({ c, cloud }: { c: Connector; cloud: CloudStatus | null }) {
  const { t } = useTranslation();
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const go = async () => {
    setError(null);
    const res = await connectManaged(c.name);
    if (res.ok) setWaiting(true);
    else setError(res.error || t("conn.couldNotStart"));
  };
  return (
    <div className="px-5 py-4 space-y-3">
      <p className="text-body text-muted">
        {t("connDetail.modalGenericBody", { title: c.title })}
      </p>
      {cloud?.signed_in ? (
        <button
          className={PILL_ACCENT + " w-full !py-2"}
          data-testid="modal-generic-one-click"
          onClick={go}
          disabled={waiting}
        >
          {waiting ? t("conn.checkBrowser") : t("connDetail.modalConnectTitle", { title: c.title })}
        </button>
      ) : (
        <ManagedLocalNotice />
      )}
      {error && <div className="text-caption text-danger">{error}</div>}
      <p className="text-caption text-faint text-center flex items-center justify-center gap-1.5">
        <span className={TAG_ACCENT}>{t("connDetail.modalRecommended")}</span> {t("connDetail.modalGenericFoot")}
      </p>
    </div>
  );
}

function SlackOneClick({ c, cloud }: { c: Connector; cloud: CloudStatus | null }) {
  const { t } = useTranslation();
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const go = async () => {
    setError(null);
    const res = await connectManaged(c.name);
    if (res.ok) setWaiting(true);
    else setError(res.error || t("conn.couldNotStartInstall"));
  };
  return (
    <div className="px-5 py-4 space-y-3">
      <p className="text-body text-muted">
        {t("connDetail.modalSlackBody")}
      </p>
      {cloud?.signed_in ? (
        <button className={PILL_ACCENT + " w-full !py-2"} data-testid="modal-add-to-slack" onClick={go} disabled={waiting}>
          {waiting ? t("conn.checkBrowser") : t("connDetail.modalSlackBtn")}
        </button>
      ) : (
        <ManagedLocalNotice />
      )}
      {error && <div className="text-caption text-danger">{error}</div>}
      <p className="text-caption text-faint text-center flex items-center justify-center gap-1.5">
        <span className={TAG_ACCENT}>{t("connDetail.modalRecommended")}</span> {t("connDetail.modalSlackFoot")}
      </p>
    </div>
  );
}

function GithubOneClick({ c, cloud }: { c: Connector; cloud: CloudStatus | null }) {
  const { t } = useTranslation();
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const go = async () => {
    setError(null);
    const res = await connectManaged(c.name);
    if (res.ok) setWaiting(true);
    else setError(res.error || t("conn.couldNotStartInstall"));
  };
  return (
    <div className="px-5 py-4 space-y-3">
      <p className="text-body text-muted">
        {t("connDetail.modalGhBody")}
      </p>
      {cloud?.signed_in ? (
        /* One button: the broker is authorize-first — it links an existing installation or
           redirects the same tab on to the install page (the old "Already installed? Link
           it" question and the Configure dead-end are gone). */
        <button className={PILL_ACCENT + " w-full !py-2"} data-testid="modal-install-github-app" onClick={() => go()} disabled={waiting}>
          {waiting ? t("conn.checkBrowser") : t("connDetail.modalGhBtn")}
        </button>
      ) : (
        <ManagedLocalNotice />
      )}
      {error && <div className="text-caption text-danger">{error}</div>}
      <p className="text-caption text-faint text-center flex items-center justify-center gap-1.5">
        <span className={TAG_ACCENT}>{t("connDetail.modalRecommended")}</span> {t("connDetail.modalGhFoot")}
      </p>
    </div>
  );
}

function HubSpotOneClick({ c, cloud }: { c: Connector; cloud: CloudStatus | null }) {
  const { t } = useTranslation();
  const [access, setAccess] = useState<"read" | "write">("read");
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const go = async () => {
    setError(null);
    const res = await connectManaged(c.name, { access });
    if (res.ok) setWaiting(true);
    else setError(res.error || t("conn.couldNotStart"));
  };
  return (
    <div className="px-5 py-4 space-y-3">
      <p className="text-body text-muted">
        {t("connDetail.modalHubBody")}
      </p>
      <div className="space-y-1.5" data-testid="hubspot-access">
        {(
          [
            ["read", t("connDetail.modalHubRead"), t("connDetail.modalHubReadBlurb")],
            ["write", t("connDetail.modalHubWrite"), t("connDetail.modalHubWriteBlurb")],
          ] as const
        ).map(([value, label, blurb]) => (
          <label key={value} className="flex items-start gap-2 text-body cursor-pointer">
            <input
              type="radio"
              name="hubspot-access"
              className="mt-0.5"
              checked={access === value}
              data-testid={`hubspot-access-${value}`}
              onChange={() => setAccess(value)}
            />
            <span>
              <span className="font-medium">{label}</span>
              <span className="block text-caption text-muted">{blurb}</span>
            </span>
          </label>
        ))}
      </div>
      {cloud?.signed_in ? (
        <button className={PILL_ACCENT + " w-full !py-2"} data-testid="modal-connect-hubspot" onClick={go} disabled={waiting}>
          {waiting ? t("conn.checkBrowser") : t("connDetail.modalHubBtn")}
        </button>
      ) : (
        <ManagedLocalNotice />
      )}
      {error && <div className="text-caption text-danger">{error}</div>}
      <p className="text-caption text-faint text-center">
        {t("connDetail.modalHubFoot")}
      </p>
    </div>
  );
}

function SlackManual({ onConnected }: { onConnected: () => void }) {
  const { t } = useTranslation();
  const [bot, setBot] = useState("");
  const [app, setApp] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async () => {
    setBusy(true);
    setError(null);
    const res = await connectConnector("slack", { bot_token: bot.trim(), app_token: app.trim() });
    setBusy(false);
    if (res.ok) onConnected();
    else setError(res.error || t("conn.couldNotConnect"));
  };
  return (
    <div className="px-5 py-4 space-y-3">
      <ol className="list-decimal pl-4 text-body text-muted space-y-1">
        <li>{t("connDetail.slackManualStep1")}</li>
        <li>{t("connDetail.slackManualStep2")}</li>
        <li>{t("connDetail.slackManualStep3")}</li>
      </ol>
      <input className={INPUT} type="password" placeholder={t("connDetail.botTokenPlaceholder")} value={bot} spellCheck={false} onChange={(e) => setBot(e.target.value)} />
      <input className={INPUT} type="password" placeholder={t("connDetail.appTokenPlaceholder")} value={app} spellCheck={false} onChange={(e) => setApp(e.target.value)} />
      <button className={PILL_LINE + " w-full !py-2"} onClick={submit} disabled={busy || !bot.trim() || !app.trim()}>
        {busy ? t("conn.validating") : t("conn.connect")}
      </button>
      {error && <div className="text-caption text-danger">{error}</div>}
      <p className="text-caption text-warnInk text-center">
        {t("connDetail.slackManualWarn")}
      </p>
    </div>
  );
}
