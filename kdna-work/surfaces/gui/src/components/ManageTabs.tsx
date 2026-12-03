import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  addMcpServer,
  allowUser,
  connectConnector,
  connectManaged,
  autofillConnector,
  connectMcpBacked,
  connectMcp,
  deleteMcpServer,
  disallowUser,
  disconnectMcp,
  fetchProviderModels,
  getMcpServers,
  getMcpTools,
  signoutMcp,
  getSettings,
  getSubscriptions,
  removeModel,
  resolveUnauthorized,
  unsubscribeChannel,
  patchMcpServer,
  reloadMcp,
  setDefaultModel,
  updateConnectorTools,
  type CloudStatus,
  type Connector,
  type DiscoveredProviderModel,
  type Subscription,
  type McpServer,
  type ModelSettings,
  type ProviderInfo,
  type ProviderModelSource,
} from "../api";
import { ModelChecklist } from "./ModelChecklist";
import { announceModelsChanged } from "../modelEvents";
import { ProviderCards, ProviderForm, useProviderSetup } from "../providers/ProviderSetup";
import { Toggle } from "./Toggle";
import { AsyncNote } from "./AsyncState";

// "2h ago"-style label for the providers' Last-used line (null when never used).
const relTime = (
  t: (k: string, o?: Record<string, unknown>) => string,
  epoch?: number | null,
): string | null => {
  if (!epoch) return null;
  const secs = Math.max(0, Math.floor(Date.now() / 1000 - epoch));
  if (secs < 90) return t("common.relJustNow");
  const mins = Math.floor(secs / 60);
  if (mins < 60) return t("common.relMinsAgo", { count: mins });
  const hrs = Math.floor(mins / 60);
  if (hrs < 48) return t("common.relHoursAgo", { count: hrs });
  return t("common.relDaysAgo", { count: Math.floor(hrs / 24) });
};

// Shared tab bodies for the Settings and Integrations pages (the old top-tab ManageModal was retired
// when Settings/Activity became full-page surfaces): ModelsTab → Settings ▸ Models; ConnectorsTab +
// McpTab → Integrations ▸ Connectors / MCP servers.
const SEC_H = "text-caption uppercase tracking-[0.05em] text-faint font-semibold";
const CARD = "rounded-tokcard border border-line bg-panel";
const BTN_BORDERED =
  "text-caption px-3 py-1.5 rounded-lg border border-line bg-paper hover:border-lineStrong shrink-0";
const BTN_ACCENT = "text-caption px-3 py-1.5 rounded-lg bg-accent text-white shrink-0 disabled:opacity-50";
const BTN_DANGER = "text-caption text-danger/80 hover:text-danger shrink-0";

/** Two-letter initials for a chip/avatar (first+last word, else first two chars). */
function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

// B5 §2.1 — form-based MCP server add (replaces the JSON paste). Transport-branched
// fields; stdio gets a confirm step showing the exact process before it is added.
// -- Configure Models tab (UX-021: the shared provider gallery + key form) ----
// Settings ▸ Models reuses onboarding §39's ProviderCards/ProviderForm so the two
// surfaces can't drift. Settings-only extras: per-card "used Nh ago", a "Remove
// key…" affordance, the global composer-picker card (gallery view), and the
// per-provider ModelChecklist / read-only model preview (form view).
// KDNA judgment-injection rendering selection (B1-measured, by model tier). The
// runtime picks compact for the local small-model tier and full for cloud models
// (agent.py → kdna_injection.rendering_for_model); this card makes that selection
// logic visible — requirement of the injection-switch task. Read-only by design:
// the policy is a measurement outcome, not a preference.
export function KdnaInjectionCard({ settings }: { settings: ModelSettings }) {
  const { t } = useTranslation();
  const inj = settings.kdna_injection;
  if (!inj) return null; // older backend without the field — hide quietly
  return (
    <details className="subpage-disclosure mt-6 border-t border-line" data-testid="kdna-injection-card">
      <summary>{t("models.injTitle")}</summary>
      <p className="text-caption text-muted mb-2.5 leading-relaxed">{t("models.injHelp")}</p>
      <div className="space-y-1.5">
        <div className="flex items-baseline gap-2 text-caption">
          <span className="font-medium shrink-0">{t("models.injSmallTier")}</span>
          <span className="text-muted">
            {inj.small_tier.models.join(" · ")} → {t("models.injCompact")}
          </span>
        </div>
        <div className="flex items-baseline gap-2 text-caption">
          <span className="font-medium shrink-0">{t("models.injCloudTier")}</span>
          <span className="text-muted">{t("models.injFull")}</span>
        </div>
      </div>
      <p className="text-caption text-faint mt-2.5" data-testid="kdna-injection-current">
        {t("models.injCurrent", { model: inj.current_model, rendering: inj.current_rendering })}
      </p>
    </details>
  );
}

export function ModelsTab() {
  const { t } = useTranslation();
  const [settings, setSettings] = useState<ModelSettings | null>(null);
  const [settingsError, setSettingsError] = useState(false);
  const [discoveredByProvider, setDiscoveredByProvider] = useState<
    Record<string, { models: DiscoveredProviderModel[]; source: ProviderModelSource; fallbackNote?: boolean }>
  >({});
  const [refreshingProvider, setRefreshingProvider] = useState<string | null>(null);

  const refreshSettings = useCallback(() => {
    getSettings()
      .then((value) => {
        setSettings(value);
        setSettingsError(false);
      })
      .catch(() => setSettingsError(true));
  }, []);

  const handleProviderSaved = useCallback(() => {
    refreshSettings();
    if (typeof announceModelsChanged === "function") announceModelsChanged();
  }, [refreshSettings]);

  const ps = useProviderSetup({ onSaved: handleProviderSaved });
  useEffect(() => {
    refreshSettings();
  }, [refreshSettings]);

  const loadProviderModels = useCallback(async (providerName: string, refresh: boolean) => {
    if (typeof fetchProviderModels !== "function") return;
    setRefreshingProvider(providerName);
    try {
      const res = await fetchProviderModels(providerName, refresh);
      setDiscoveredByProvider((cur) => ({
        ...cur,
        [providerName]: {
          models: res.models,
          source: res.source,
          fallbackNote: !res.ok || (refresh && res.source === "fallback"),
        },
      }));
    } catch {
      setDiscoveredByProvider((cur) => ({
        ...cur,
        [providerName]: {
          models: cur[providerName]?.models || [],
          source: "fallback",
          fallbackNote: true,
        },
      }));
    } finally {
      setRefreshingProvider((cur) => (cur === providerName ? null : cur));
    }
  }, []);

  const activeSel = ps.sel;
  const activeConfigured = Boolean(ps.info?.configured);
  useEffect(() => {
    if (activeSel && activeConfigured && !discoveredByProvider[activeSel]) {
      void loadProviderModels(activeSel, false);
    }
  }, [activeSel, activeConfigured, discoveredByProvider, loadProviderModels]);

  const activeDiscovery = activeSel ? discoveredByProvider[activeSel] : undefined;
  const mergedSuggested = useMemo(() => {
    const base = ps.info?.suggested_models || [];
    const discovered = (activeDiscovery?.models || []).map((m) => m.id);
    if (!discovered.length) return base;
    return Array.from(new Set([...discovered, ...base]));
  }, [ps.info?.suggested_models, activeDiscovery?.models]);

  const discoveredMeta = useMemo(() => {
    const map: Record<string, DiscoveredProviderModel> = {};
    for (const item of activeDiscovery?.models || []) {
      map[item.id] = item;
    }
    return map;
  }, [activeDiscovery?.models]);

  const settingsNotice = settingsError ? <AsyncNote kind="error" onRetry={refreshSettings} testId="models-settings-error" /> : null;
  if (!settings) return settingsNotice || <AsyncNote kind="loading" testId="models-settings-loading" />;

  const info = ps.info;
  const knownNames = ps.providers.map((p) => p.name);

  if (ps.sel === null) {
    return (
      <div>
        {settingsNotice}
        <ProviderCards ps={ps} tp="set" gridClass="grid grid-cols-2 xl:grid-cols-3 gap-2.5" lastUsed />
        <ComposerPickerCard
          settings={settings}
          providers={ps.providers}
          onChanged={() => {
            refreshSettings();
            if (typeof announceModelsChanged === "function") announceModelsChanged();
          }}
        />
        <KdnaInjectionCard settings={settings} />
      </div>
    );
  }

  const source: ProviderModelSource = activeDiscovery?.source || "fallback";
  const sourceLabel =
    source === "live"
      ? t("models.sourceLive")
      : source === "cache"
        ? t("models.sourceCache")
        : t("models.sourceFallback");
  const sourceTone =
    source === "live"
      ? "aik-badge-ok"
      : source === "cache"
        ? "aik-badge-accent"
        : "aik-badge-neutral";

  return (
    <div>
      {settingsNotice}
      <ProviderForm
        ps={ps}
        tp="set"
        footer={
          ps.credentialed ? (
            <button
              className="text-caption text-danger/80 hover:text-danger hover:underline underline-offset-2"
              data-testid="set-remove-key"
              onClick={() => {
                if (window.confirm(t("models.removeKeyConfirm", { title: info?.title ?? "" }))) ps.removeKey();
              }}
            >
              {t("models.removeKey")}
            </button>
          ) : null
        }
      />

      {ps.sel === "openai" && settings.source === "env" && (
        <p className="text-caption text-muted mt-3 leading-relaxed">
          {t("models.envKeyNotePre")}
          <code>OPENAI_API_KEY</code>
          {t("models.envKeyNotePost")}
        </p>
      )}

      {info?.configured ? (
        <div className="mt-6">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
            <div className="flex items-center gap-2">
              <div className={SEC_H}>{t("shell.settingsModels")}</div>
              <span className={`aik-badge ${sourceTone}`} data-testid="models-source-badge">
                {sourceLabel}
              </span>
            </div>
            <button
              type="button"
              className={BTN_BORDERED}
              data-testid="models-refresh-btn"
              disabled={refreshingProvider === ps.sel}
              onClick={() => ps.sel && void loadProviderModels(ps.sel, true)}
            >
              {refreshingProvider === ps.sel ? t("models.refreshingModels") : t("models.refreshModels")}
            </button>
          </div>
          <p className="text-caption text-muted mb-2.5 leading-relaxed">
            {t("models.checklistHelp")}
          </p>
          {activeDiscovery?.fallbackNote && (
            <p className="text-caption text-muted mb-2" role="status" data-testid="models-fallback-note">
              {t("models.refreshFallbackNote")}
            </p>
          )}
          <ModelChecklist
            provider={ps.sel}
            knownProviders={knownNames}
            suggested={mergedSuggested}
            curated={settings.models}
            defaultModel={settings.model}
            labels={settings.model_labels}
            discoveredMeta={discoveredMeta}
            onChanged={(next) => setSettings((s) => (s ? { ...s, models: next.models, model: next.model } : s))}
          />
        </div>
      ) : (
        // Unconfigured providers still show their curated models as a read-only preview — what a
        // key unlocks is part of deciding to get one at all (owner ask, 2026-07-04).
        (info?.suggested_models?.length || 0) > 0 && (
          <div className="mt-6" data-testid="model-preview">
            <div className={SEC_H + " mb-1.5"}>{t("models.included")}</div>
            <p className="text-caption text-muted mb-2.5 leading-relaxed">
              {t("models.includedHelp")}
            </p>
            <div className="space-y-1">
              {(info?.suggested_models || []).map((m) => {
                const full = ps.sel === "openai" ? m : `${ps.sel}:${m}`;
                return (
                  <div
                    key={m}
                    className="px-2.5 py-1.5 rounded-lg border border-line bg-paper text-body text-muted"
                    title={full}
                  >
                    {settings.model_labels?.[full] || m}
                  </div>
                );
              })}
            </div>
          </div>
        )
      )}
      <KdnaInjectionCard settings={settings} />
    </div>
  );
}

// The gallery view's "In the composer's picker" card: every curated model across providers,
// with its provider tag. Unticking removes it from the picker; adding happens from a
// provider's card (the ModelChecklist there has the suggested list + free-type add).
function ComposerPickerCard({
  settings,
  providers,
  onChanged,
}: {
  settings: ModelSettings;
  providers: ProviderInfo[];
  onChanged: () => void;
}) {
  const { t } = useTranslation();
  const names = providers.map((p) => p.name);
  const provOf = (id: string) => {
    const i = id.indexOf(":");
    return i > 0 && names.includes(id.slice(0, i)) ? id.slice(0, i) : "openai";
  };
  const tag = (id: string) => {
    const p = providers.find((x) => x.name === provOf(id));
    return (p?.title || provOf(id)).split(" (")[0];
  };
  // When the default model's provider isn't connected, the server still seeds
  // it into `models` — drop that phantom row here (connected non-default rows,
  // e.g. keyless Ollama, stay visible).
  const visibleModels =
    settings.model_ready === false
      ? settings.models.filter((id) => id !== settings.model)
      : settings.models;
  return (
    <div className="mt-6" data-testid="composer-picker">
      <div className={SEC_H + " mb-1.5"}>{t("models.pickerTitle")}</div>
      <p className="text-caption text-muted mb-2.5 leading-relaxed">
        {t("models.pickerHelp")}
      </p>
      {visibleModels.length === 0 && (
        // The server keeps the unconfigured default in `models` so the picker
        // mechanics stay stable — but presenting it here as a connected,
        // default-badged row is exactly the "preloaded models" false claim.
        // Unconnected → honest empty state instead.
        <div className="text-caption text-faint" data-testid="picker-empty">
          {t("models.pickerEmpty")}
        </div>
      )}
      <div className="mlist">
        {visibleModels.map((id) => {
          const isDefault = id === settings.model;
          return (
            <div className="mlist-row" key={id}>
              <label className="mlist-main">
                <input
                  type="checkbox"
                  checked
                  disabled={isDefault}
                  title={isDefault ? t("models.defaultLocked") : t("models.removeFromPicker")}
                  onChange={() => removeModel(id).then((r) => r.ok && onChanged())}
                />
                <span className="mlist-name" title={id}>
                  {(settings.model_labels?.[id] || id).replace(/\s*·\s*[^·]+$/, "").trim()}
                </span>
              </label>
              <span className="text-caption text-faint mr-2 shrink-0">{tag(id)}</span>
              {isDefault ? (
                <span className="mlist-default">{t("models.default")}</span>
              ) : (
                <button className="mlist-make" onClick={() => setDefaultModel(id).then(() => onChanged())}>
                  {t("models.makeDefault")}
                </button>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

// Curated OAuth quick-adds: remote MCP servers with browser sign-in (OAuth 2.1 + DCR) —
// no keys to paste, tokens stay in the local secret store. First: Granola.
const MCP_PRESETS: { name: string; label: string; blurbKey: string; config: Record<string, any> }[] = [
  {
    name: "granola",
    label: "Granola",
    blurbKey: "conn.presetGranola",
    config: { type: "http", url: "https://mcp.granola.ai/mcp", auth: "oauth" },
  },
  {
    // B5 §10.1 — WebBridge PoC result: our MCP client is protocol-compatible with
    // kimi-webbridge (16 tools listed, calls round-trip, errors surfaced faithfully),
    // so it earns a one-click preset. The logged-in page operation needs the Kimi
    // WebBridge Chrome extension installed + connected to this daemon (env dependency,
    // not a protocol gap). Default recommendation stays the self-built CDP path (§10.2).
    name: "webbridge",
    label: "Kimi WebBridge",
    blurbKey: "conn.presetWebbridge",
    config: { command: "npx", args: ["kimi-webbridge", "mcp"] },
  },
];

export function McpTab() {
  const { t } = useTranslation();
  const [servers, setServers] = useState<McpServer[]>([]);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [loaded, setLoaded] = useState(false);
  const [readError, setReadError] = useState(false);
  const refresh = () => getMcpServers().then(rows => { setServers(rows); setLoaded(true); setReadError(false); }).catch(() => setReadError(true));
  useEffect(() => {
    refresh();
  }, []);

  // While a browser sign-in is in flight, poll so the row flips to connected (or
  // surfaces the error) without the user having to touch anything.
  const authorizing = servers.some((s) => s.status === "authorizing");
  useEffect(() => {
    if (!authorizing) return;
    const t = window.setInterval(refresh, 2000);
    return () => window.clearInterval(t);
  }, [authorizing]);

  const toggle = async (s: McpServer) => {
    await patchMcpServer(s.name, { enabled: !s.enabled });
    refresh();
  };
  const remove = async (s: McpServer) => {
    await deleteMcpServer(s.name);
    refresh();
  };

  return (
    <div className="space-y-3">
      <p className="text-caption text-muted leading-relaxed">
        {t("conn.mcpSubLongPre")}
        <button
          className="text-accent font-medium hover:underline"
          onClick={() => reloadMcp().then(refresh)}
        >
          {t("conn.reloadNow")}
        </button>
        {t("conn.mcpSubLongPost")}
      </p>

      {readError && <AsyncNote kind="error" onRetry={refresh} testId="mcp-read-error" />}
      {!loaded && !readError && <AsyncNote kind="loading" testId="mcp-loading" />}
      {loaded && !readError && servers.length === 0 && !adding ? (
        <div className={CARD + " p-4 text-body text-muted"}>
          {t("conn.mcpEmpty")}{" "}
          <button className="text-accent font-medium" onClick={() => setAdding(true)}>
            {t("conn.mcpAddOne")}
          </button>
        </div>
      ) : (
        <div className="space-y-2">
          {servers.map((s) => (
            <McpRow
              key={s.name}
              server={s}
              onToggle={() => toggle(s)}
              onRemove={() => remove(s)}
              onRefresh={refresh}
            />
          ))}
        </div>
      )}

      {/* One-click OAuth presets not yet configured. */}
      {loaded && !readError && MCP_PRESETS.filter((p) => !servers.some((s) => s.name === p.name)).map((p) => (
        <div key={p.name} className={CARD + " p-3.5 flex items-center gap-3"} data-testid={`mcp-preset-${p.name}`}>
          <div className="flex-1 min-w-0">
            <div className="text-body font-medium">{p.label}</div>
            <div className="text-caption text-faint">{t(p.blurbKey)}</div>
          </div>
          <button
            className={BTN_ACCENT}
            onClick={async () => {
              await addMcpServer(p.name, p.config);
              await connectMcp(p.name); // opens the browser sign-in right away
              refresh();
            }}
          >
            {t("conn.connect")}
          </button>
        </div>
      ))}

      {adding ? (
        <AddForm
          onCancel={() => {
            setAdding(false);
            setError(null);
          }}
          onError={setError}
          onAdded={() => {
            setAdding(false);
            setError(null);
            refresh();
          }}
        />
      ) : servers.length > 0 ? (
        <button className={BTN_ACCENT} onClick={() => setAdding(true)}>
          {t("conn.mcpAdd")}
        </button>
      ) : null}
      {error && <div className="text-caption text-danger">{error}</div>}
    </div>
  );
}

function McpRow({
  server,
  onToggle,
  onRemove,
  onRefresh,
}: {
  server: McpServer;
  onToggle: () => void;
  onRemove: () => void;
  onRefresh: () => void;
}) {
  const { t } = useTranslation();
  const [tools, setTools] = useState<{ name: string; description: string }[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [toolErr, setToolErr] = useState<string | null>(null);

  const isOauth = server.auth === "oauth";
  const authorizing = server.status === "authorizing";
  const signIn = async () => {
    await connectMcp(server.name); // browser opens; the tab's poll flips the status
    onRefresh();
  };
  const signOut = async () => {
    await signoutMcp(server.name);
    onRefresh();
  };
  const stop = async () => {
    await disconnectMcp(server.name);
    onRefresh();
  };
  const trust = server.trust ?? "gated";
  const setTrust = async (next: "trusted" | "gated") => {
    // trusted → requires_approval=false; anything else stays gated (fail-closed).
    await patchMcpServer(server.name, {
      trust: next,
      requires_approval: next !== "trusted",
    });
    onRefresh();
  };

  const loadTools = async () => {
    if (tools) {
      setTools(null);
      return;
    }
    setBusy(true);
    setToolErr(null);
    const res = await getMcpTools(server.name);
    setBusy(false);
    if (res.ok) setTools(res.tools);
    else setToolErr(res.error || t("mcpSrv.failedToConnect"));
  };

  return (
    <div className={CARD + " p-3.5"}>
      <div className="flex items-center gap-3">
        <Toggle checked={server.enabled} onChange={onToggle} title={t("models.enableServer")} />
        <div className="flex-1 min-w-0">
          <div className="text-body font-medium flex items-center gap-2">
            {server.name}
            <span
              className={`text-caption px-1.5 py-0.5 rounded-full border ${
                trust === "trusted"
                  ? "text-accent border-accent/40 bg-accentSoft"
                  : trust === "blocked"
                    ? "text-danger border-danger/40"
                    : "text-muted border-line"
              }`}
              data-testid={`mcp-trust-${server.name}`}
            >
              {t(`mcpSrv.trust_${trust}`, { defaultValue: trust })}
            </span>
          </div>
          <div className="text-caption text-faint">
            {server.transport} ·{" "}
            {authorizing
              ? t("conn.rowSigningIn")
              : t(`mcpSrv.status_${server.status}`, { defaultValue: server.status.replace("_", " ") })}
            {server.tool_count != null ? t("conn.rowTools", { count: server.tool_count }) : ""}
            {server.requires_approval ? t("conn.rowAsks") : ""}
            {isOauth ? t("conn.rowOauth") : ""}
          </div>
          {server.transport === "stdio" && server.stdio_command && (
            <div className="text-caption font-mono text-faint mt-1" data-testid={`mcp-stdio-${server.name}`}>
              {t("conn.rowStarts", { command: server.stdio_command })}
            </div>
          )}
        </div>
        {server.status === "connected" && (
          <button
            className="text-caption text-muted hover:text-ink shrink-0"
            onClick={stop}
            data-testid={`mcp-stop-${server.name}`}
          >
            {t("mcpSrv.stop")}
          </button>
        )}
        {isOauth &&
          (server.status === "needs_auth" ? (
            <button className={BTN_ACCENT} onClick={signIn} data-testid={`mcp-signin-${server.name}`}>
              {t("conn.signIn")}
            </button>
          ) : authorizing ? (
            <span className="text-caption text-muted shrink-0">{t("conn.waitingBrowser")}</span>
          ) : server.status === "connected" ? (
            <button
              className="text-caption text-muted hover:text-ink shrink-0"
              onClick={signOut}
              data-testid={`mcp-signout-${server.name}`}
            >
              {t("conn.signOut")}
            </button>
          ) : null)}
        <button
          className="text-caption text-muted hover:text-ink shrink-0"
          onClick={loadTools}
          disabled={busy}
        >
          {busy ? "…" : tools ? t("mcpSrv.hideTools") : t("mcpSrv.tools")}
        </button>
        {trust !== "blocked" && (
          <button
            className="text-caption text-muted hover:text-ink shrink-0"
            onClick={() => setTrust(trust === "trusted" ? "gated" : "trusted")}
            title={trust === "trusted" ? t("mcpSrv.downgrade") : t("mcpSrv.trustThis")}
            data-testid={`mcp-trust-toggle-${server.name}`}
          >
            {trust === "trusted" ? t("mcpSrv.downgrade") : t("mcpSrv.trustThis")}
          </button>
        )}
        <button className={BTN_DANGER} onClick={onRemove}>
          {t("common.remove")}
        </button>
      </div>
      {server.last_error && server.status !== "connected" && (
        <div className="text-caption text-danger mt-1.5">{server.last_error}</div>
      )}
      {toolErr && <div className="text-caption text-danger mt-1.5">{toolErr}</div>}
      {tools && (
        <div className="mt-2.5 pt-2.5 border-t border-line flex flex-wrap gap-1.5">
          {tools.length === 0 && <div className="text-caption text-faint">{t("models.noTools")}</div>}
          {tools.map((t) => (
            <span
              key={t.name}
              title={t.description}
              className="font-mono text-caption px-1.5 py-0.5 rounded-md bg-paper border border-line"
            >
              {t.name}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

function AddForm({
  onCancel,
  onAdded,
  onError,
}: {
  onCancel: () => void;
  onAdded: () => void;
  onError: (e: string | null) => void;
}) {
  const [transport, setTransport] = useState<"stdio" | "http">("stdio");
  const [name, setName] = useState("");
  const [command, setCommand] = useState("");
  const [args, setArgs] = useState("");
  const [url, setUrl] = useState("");
  const [auth, setAuth] = useState<"none" | "oauth">("none");
  const [trust, setTrust] = useState<"trusted" | "gated">("gated");
  const [envLines, setEnvLines] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const { t } = useTranslation();

  const stdioCommand = [command.trim(), args.trim()]
    .filter(Boolean)
    .join(" ");

  const kv = (lines: string): Record<string, string> => {
    const out: Record<string, string> = {};
    for (const line of lines.split("\n")) {
      const m = /^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$/.exec(line);
      if (m) out[m[1]] = m[2];
    }
    return out;
  };

  const save = async () => {
    onError(null);
    const trimmed = name.trim();
    if (!trimmed) {
      onError(t("mcpSrv.nameRequired"));
      return;
    }
    if (transport === "stdio" && !command.trim()) {
      onError(t("mcpSrv.stdioNeedsCommand"));
      return;
    }
    if (transport === "http" && !url.trim()) {
      onError(t("mcpSrv.httpNeedsUrl"));
      return;
    }
    if (transport === "stdio" && !confirmed) {
      onError(t("mcpSrv.confirmBeforeAdd"));
      return;
    }
    const config: Record<string, any> = {
      enabled: true,
      trust,
      requires_approval: trust !== "trusted",
    };
    if (transport === "stdio") {
      config.command = command.trim();
      const a = args.split(" ").filter(Boolean);
      if (a.length) config.args = a;
      const env = kv(envLines);
      if (Object.keys(env).length) config.env = env;
    } else {
      config.type = "http";
      config.url = url.trim();
      if (auth === "oauth") config.auth = "oauth";
    }
    const res = await addMcpServer(trimmed, config);
    if (res.ok) onAdded();
    else onError(res.error || t("conn.addFailed"));
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2">
        <span className="text-caption text-muted">{t("mcpSrv.transport")}</span>
        {(["stdio", "http"] as const).map((t) => (
          <button
            key={t}
            data-testid={`mcp-add-transport-${t}`}
            onClick={() => {
              setTransport(t);
              setConfirmed(false);
            }}
            className={`px-2.5 py-1 rounded-full text-caption border ${
              transport === t ? "bg-accentSoft text-accent border-lineStrong" : "border-line text-muted"
            }`}
          >
            {t}
          </button>
        ))}
      </div>
      <input
        placeholder={t("mcpSrv.serverName")}
        value={name}
        onChange={(e) => setName(e.target.value)}
        data-testid="mcp-add-name"
        className="w-full text-caption px-3 py-2 rounded-lg border border-line bg-paper text-ink outline-none focus:border-accent"
      />
      {transport === "stdio" ? (
        <>
          <input
            placeholder={t("mcpSrv.command")}
            value={command}
            onChange={(e) => setCommand(e.target.value)}
            data-testid="mcp-add-command"
            className="w-full text-caption px-3 py-2 rounded-lg border border-line bg-paper text-ink outline-none focus:border-accent"
          />
          <input
            placeholder={t("mcpSrv.args")}
            value={args}
            onChange={(e) => setArgs(e.target.value)}
            className="w-full text-caption px-3 py-2 rounded-lg border border-line bg-paper text-ink outline-none focus:border-accent"
          />
          <textarea
            placeholder={t("mcpSrv.envLines")}
            value={envLines}
            onChange={(e) => setEnvLines(e.target.value)}
            rows={2}
            className="w-full font-mono text-caption px-3 py-2 rounded-lg border border-line bg-paper text-ink outline-none focus:border-accent resize-y"
          />
          {stdioCommand && (
            <div
              className="text-caption font-mono px-3 py-2 rounded-lg border border-line bg-paper text-ink"
              data-testid="mcp-add-stdio-preview"
            >
              {t("mcpSrv.startsOnSession")}: {stdioCommand}
            </div>
          )}
          {stdioCommand && (
            <label className="flex items-center gap-2 text-caption text-muted">
              <input
                type="checkbox"
                checked={confirmed}
                onChange={(e) => setConfirmed(e.target.checked)}
                data-testid="mcp-add-stdio-confirm"
              />
              {t("mcpSrv.confirmProcess")}
            </label>
          )}
        </>
      ) : (
        <>
          <input
            placeholder={t("mcpSrv.url")}
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            data-testid="mcp-add-url"
            className="w-full text-caption px-3 py-2 rounded-lg border border-line bg-paper text-ink outline-none focus:border-accent"
          />
          <select
            aria-label={t("conn.signIn")}
            value={auth}
            onChange={(e) => setAuth(e.target.value as "none" | "oauth")}
            className="w-full text-caption px-3 py-2 rounded-lg border border-line bg-paper text-ink outline-none focus:border-accent"
          >
            <option value="none">{t("mcpSrv.noAuth")}</option>
            <option value="oauth">{t("mcpSrv.oauthSignIn")}</option>
          </select>
        </>
      )}
      <div className="flex items-center gap-2">
        <span className="text-caption text-muted">{t("mcpSrv.trust")}</span>
        {(["gated", "trusted"] as const).map((t) => (
          <button
            key={t}
            data-testid={`mcp-add-trust-${t}`}
            onClick={() => setTrust(t)}
            className={`px-2.5 py-1 rounded-full text-caption border ${
              trust === t ? "bg-accentSoft text-accent border-lineStrong" : "border-line text-muted"
            }`}
          >
            {t}
          </button>
        ))}
      </div>
      <div className="flex items-center gap-3">
        <button className={BTN_ACCENT} onClick={save} data-testid="mcp-add-save">
          {t("mcpSrv.addServer")}
        </button>
        <button className="text-caption text-muted hover:text-ink" onClick={onCancel}>
          {t("mcpSrv.cancel")}
        </button>
      </div>
    </div>
  );
}

// -- Connectors ---------------------------------------------------------------
// The Connectors tab body moved to connectors/ConnectorsSection.tsx (UX-DECISIONS
// §21: connected-first list + per-connector detail subpages). This file keeps the
// shared building blocks the detail pages reuse: ConnectSetup, ConnectorTools, and
// the two-way blocks (Allowlist/Unauthorized/ListeningSessions).

// Parked messages from senders not on the allow-list (§19). The gateway keeps what they said
// instead of dropping it, so first contact is one step: Allow & deliver replays the original
// message through the normal inbound path — no "message the bot again".
// With `teamId` (the Slack-workspaces page) only that workspace's parked messages show;
// resolving routes the allow to the right workspace server-side (the item carries its team).
export function UnauthorizedBlock({
  c,
  onChanged,
  teamId,
}: {
  c: Connector;
  onChanged: () => void;
  teamId?: string;
}) {
  const { t } = useTranslation();
  const items = (c.unauthorized ?? []).filter(
    (m) => teamId === undefined || m.team_id === teamId,
  );
  if (items.length === 0) return null;
  const act = async (id: string, action: "dismiss" | "allow" | "allow_deliver") => {
    await resolveUnauthorized(c.name, id, action);
    onChanged();
  };
  return (
    <div
      className="border-t border-line px-3.5 py-3"
      data-testid={teamId ? `unauthorized-${c.name}-${teamId}` : `unauthorized-${c.name}`}
    >
      <div className={SEC_H + " mb-2"}>
        {t("conn.parkedTitle", { count: items.length })}
      </div>
      <div className="space-y-2">
        {items.map((m) => (
          <div key={m.id} className="rounded-xl border border-line bg-paper p-2.5">
            <div className="flex items-center gap-2 text-caption text-muted">
              <span className="font-medium text-ink">{m.user_name || m.user_id}</span>
              <span>{t("conn.parkedIn", { chat: m.chat_name || m.chat_id })}</span>
              <span className="ml-auto shrink-0">{relTime(t, m.ts) || ""}</span>
            </div>
            <div className="text-caption mt-1 break-words">{m.text}</div>
            <div className="flex items-center gap-1.5 mt-2">
              <button
                className="text-caption px-2 py-1 rounded-md bg-accent text-white"
                data-testid={`parked-allow-deliver-${m.id}`}
                title={t("slack.allowDeliverHint")}
                onClick={() => act(m.id, "allow_deliver")}
              >
                {t("slack.allowDeliver")}
              </button>
              <button
                className={BTN_BORDERED}
                data-testid={`parked-allow-${m.id}`}
                title={t("slack.allowOnlyHint")}
                onClick={() => act(m.id, "allow")}
              >
                {t("slack.allowOnly")}
              </button>
              <button
                className="text-caption px-2 py-1 rounded-md text-faint hover:text-danger"
                data-testid={`parked-dismiss-${m.id}`}
                title={t("slack.dismissHint")}
                onClick={() => act(m.id, "dismiss")}
              >
                {t("common.dismiss")}
              </button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

// Which sessions listen to this connector's channels — the per-connector cut of the global
// Channel-subscriptions table (Integrations ▸ Messaging routing). Subscribing happens from a
// session's Sources ▸ Channels panel; here the owner can see and revoke.
export function ListeningSessionsBlock({ c }: { c: Connector }) {
  const { t } = useTranslation();
  const [subs, setSubs] = useState<Subscription[] | null>(null);
  const [readError, setReadError] = useState(false);
  const load = () => getSubscriptions().then(rows => { setSubs(rows); setReadError(false); }).catch(() => setReadError(true));
  useEffect(() => {
    load();
  }, [c.name]);
  const platformOf = (channel: string) =>
    channel.includes(":") ? channel.split(":")[0] : "slack";
  const mine = (subs ?? []).filter((s) => platformOf(s.channel) === c.name);
  return (
    <div className="border-t border-line px-3.5 py-3" data-testid={`listening-${c.name}`}>
      <div className={SEC_H + " mb-2"}>
        {subs === null ? t("conn.listeningTitleUnknown", { title: c.title }) : t("conn.listeningTitle", { title: c.title, count: mine.length })}
      </div>
      {readError && <AsyncNote kind="error" onRetry={load} testId={`listening-${c.name}-error`} />}
      {subs === null && !readError && <AsyncNote kind="loading" />}
      {subs !== null && !readError && mine.length === 0 ? (
        <div className="text-caption text-faint">
          {t("conn.listeningEmpty")}
        </div>
      ) : (
        <div className="space-y-1.5">
          {mine.map((s) => (
            <div className="flex items-center gap-2 text-caption" key={s.session_id + s.channel}>
              <span className="min-w-0 truncate" title={s.session_id}>
                {s.session_title || s.session_id}
                {s.agent ? <span className="text-faint"> · {s.agent}</span> : null}
              </span>
              <span className="text-muted shrink-0" title={s.channel}>
                ← {s.channel_name ? `#${s.channel_name}` : s.channel}
              </span>
              <button
                className="ml-auto text-faint hover:text-danger shrink-0"
                title={t("slack.unsubscribe")}
                onClick={async () => {
                  await unsubscribeChannel(s.session_id, s.channel);
                  load();
                }}
              >
                ×
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// Who may message this two-way bot. Recent senders surface here once they DM/mention the bot, so you
// can Allow them; allowed users are chips you can remove. (Was orphaned in the super-agent view.)
// With `teamId` (the Slack-workspaces page) the list is that WORKSPACE's — ids are
// workspace-scoped, so allow/remove target `slack:team:<id>` and recents filter to the team.
export function AllowlistBlock({
  c,
  onChanged,
  teamId,
  allowed,
  allowedNames,
}: {
  c: Connector;
  onChanged: () => void;
  teamId?: string;
  allowed?: string[];
  allowedNames?: Record<string, string | null>;
}) {
  const { t } = useTranslation();
  const allowedUsers = allowed ?? c.allowed_users;
  const names = allowedNames ?? c.allowed_user_names;
  const recent = (c.recent ?? []).filter(
    (r) => teamId === undefined || r.team_id === teamId,
  );
  const unknownRecent = recent.filter((r) => !r.authorized);

  return (
    <div className="border-t border-line px-3.5 py-3 grid grid-cols-2 gap-5">
      <div>
        <div className={SEC_H + " mb-2"}>{t("slack.allowedToMessage")}</div>
        <div className="flex flex-wrap gap-1.5">
          {allowedUsers.length === 0 && (
            <span className="text-caption text-faint">{t("slack.nobodyYet")}</span>
          )}
          {allowedUsers.map((u) => (
            <span
              key={u}
              className="inline-flex items-center gap-1.5 pl-2 pr-1 py-1 rounded-full bg-paper border border-line text-caption"
              title={`id ${u}`}
            >
              <span className="w-4 h-4 rounded-full bg-accentSoft text-accent grid place-items-center text-caption font-bold">
                {initials(names?.[u] || u)}
              </span>
              {names?.[u] || u}
              <button
                className="w-4 h-4 grid place-items-center text-faint hover:text-danger"
                title={t("common.remove")}
                onClick={async () => {
                  await disallowUser(c.name, u, teamId);
                  onChanged();
                }}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      </div>
      <div>
        <div className={SEC_H + " mb-2"}>{t("slack.recentSenders")}</div>
        {unknownRecent.length === 0 ? (
          <div className="text-caption text-faint">{t("slack.noSendersYet")}</div>
        ) : (
          <div className="space-y-1.5">
            {unknownRecent.map((r) => (
              <div className="flex items-center gap-2 text-caption" key={r.user_id}>
                <span className="w-5 h-5 rounded-full bg-paper border border-line grid place-items-center text-caption font-bold text-muted shrink-0">
                  {initials(r.user_name || "?")}
                </span>
                <span className="min-w-0 truncate" title={`id ${r.user_id}`}>
                  {r.user_name || t("conn.unknownUser")} <span className="text-faint">· {r.chat_type}</span>
                </span>
                <button
                  className="ml-auto text-caption px-2 py-0.5 rounded-md bg-accent text-white shrink-0"
                  onClick={async () => {
                    await allowUser(c.name, r.user_id, teamId);
                    onChanged();
                  }}
                >
                  {t("conn.allowBtn")}
                </button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export function ConnectorTools({ c, onChanged }: { c: Connector; onChanged: () => void }) {
  const { t } = useTranslation();
  const toggle = async (toolName: string, enabled: boolean) => {
    await updateConnectorTools(c.name, { [toolName]: enabled });
    onChanged();
  };
  if (!c.tools?.length)
    return (
      <div className="border-t border-line px-3.5 py-3 text-caption text-muted">
        {t("conn.noToolsConnector")}
      </div>
    );
  return (
    <div className="border-t border-line px-3.5 py-3">
      <div className={SEC_H + " mb-2"}>{t("conn.toolsExposed")}</div>
      <div className="space-y-1.5">
        {c.tools.map((tool) => (
          <label
            className="flex items-start gap-2.5 p-2 rounded-lg border border-line bg-paper"
            key={tool.name}
          >
            <input
              type="checkbox"
              className="mt-0.5 shrink-0"
              checked={tool.enabled}
              onChange={(e) => toggle(tool.name, e.target.checked)}
            />
            <span className="min-w-0">
              <span className="block text-body">{tool.label}</span>
              <span className="block text-caption text-faint">
                {tool.name} · {tool.kind} · {t("conn.asksApproval")}
              </span>
              <span className="block text-caption text-faint">{tool.description}</span>
            </span>
          </label>
        ))}
      </div>
    </div>
  );
}

// Exported: also hosted inside the SourcesDrawer's connect-in-context child panel, so a
// recommended connector can be connected without leaving the session (owner ask, 2026-07-03).
export function ConnectSetup({
  c,
  cloud,
  onConnected,
  manualOnly = false,
}: {
  c: Connector;
  cloud: CloudStatus | null;
  onConnected: () => void;
  // The add-modal's Manual pane: the one-click button lives on the sibling
  // pill, so don't render the managed block again here.
  manualOnly?: boolean;
}) {
  const { t } = useTranslation();
  const [values, setValues] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false); // managed flow: browser is open
  const [error, setError] = useState<string | null>(null);
  // 邮件向导 2026-09-20（设计 §4.4）：7 个字段 → 2 个必填 + 折叠。`advanced` fields exist but do
  // not stand in front of the user, and what the server can fill in (email servers from the
  // address) is shown as a fact — with the host/port block opening by itself only when the
  // server says it could NOT recognize the domain.
  const [advanced, setAdvanced] = useState(false);
  const [auto, setAuto] = useState<{ known: boolean; values: Record<string, string>; note: string } | null>(null);
  // The order of the fields the user sees is the descriptor's own order — unchanged for every
  // connector that has nothing folded; only the FOLDED ones move down into the advanced block.
  const visibleFields = c.fields.filter((f) => !f.advanced);
  const advancedFields = c.fields.filter((f) => !f.required && f.advanced);

  // Ask the server what it can fill, from what the user has typed so far. Debounced so a pasted
  // address costs one call; a connector without an auto-fill hook never calls at all.
  useEffect(() => {
    if (!c.autofill) return;
    const timer = setTimeout(async () => {
      try {
        const result = await autofillConnector(c.name, values);
        setAuto({ known: !!result.known, values: result.values || {}, note: result.note || "" });
      } catch {
        setAuto(null); // an unreachable server never invents a host either
      }
    }, 250);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [c.autofill, c.name, JSON.stringify(values)]);

  // "address@domain" — a half-typed `me@` is not an unrecognized domain, it is not yet an answer,
  // so the wizard stays quiet until there is a domain to have an opinion about.
  const typedAddress =
    c.fields.some((f) => f.key === "address" && f.required) &&
    /^[^@\s]+@[^@\s]+$/.test(values.address || "");
  // Unknown domain → the host/port block opens itself and says why. Known (or still typing) → the
  // detected servers are stated and the folded block stays folded.
  const mustAskForServers = !!auto && !auto.known && typedAddress;
  const showAdvanced = advanced || mustAskForServers;

  const submit = async () => {
    setBusy(true);
    setError(null);
    const res = await connectConnector(c.name, values);
    setBusy(false);
    if (res.ok) onConnected();
    else setError(res.error || t("conn.couldNotConnect"));
  };

  const oneClick = async () => {
    setError(null);
    const res = await connectManaged(c.name);
    // Completion arrives via the tab's poll: the broker form-POSTs the profile
    // to the sidecar, the connector flips to connected, this card closes itself.
    if (res.ok) setWaiting(true);
    else setError(res.error || t("conn.couldNotStartManaged"));
  };

  const mcpOneClick = async () => {
    setError(null);
    const res = await connectMcpBacked(c.name);
    // Completion likewise arrives via the poll — the sidecar flips the connector
    // to connected once the local OAuth flow lands.
    if (res.ok) setWaiting(true);
    else setError(res.error || t("conn.couldNotStart"));
  };

  return (
    <div className="border-t border-line px-3.5 py-3 space-y-3">
      {/* 诚实标注（设计 §4.4）：单向连接器在这里把话说清楚，而不是让一个邮箱看起来双向。
          同一句话来自服务端描述符，CLI 打的是同一份。 */}
      {c.one_way_note && (
        <div className="text-caption text-muted" data-testid="conn-one-way-note">
          {t("conn.oneWay", { defaultValue: c.one_way_note })}
        </div>
      )}
      {c.mcp && !manualOnly && (
        /* MCP-backed one-click needs no cloud sign-in — the OAuth flow is local. */
        <div className="space-y-2" data-testid="mcp-connect">
          <button className={BTN_ACCENT} onClick={mcpOneClick} disabled={waiting}>
            {waiting ? t("conn.checkBrowser") : t("conn.connectOneClick", { title: c.title })}
          </button>
          {c.fields.length > 0 && (
            <div className="text-caption text-faint">{t("conn.orManual")}</div>
          )}
        </div>
      )}
      {c.managed && !c.mcp && !manualOnly && cloud !== null && (
        <div className="space-y-2" data-testid="managed-connect">
          {c.managed_paused ? (
            // One-click temporarily off (e.g. Google pending CASA verification):
            // a visibly-parked button, and the manual path below stays fully live.
            <>
              <button className={BTN_ACCENT + " opacity-50"} disabled data-testid="managed-coming-soon">
                {t("conn.connectOneClick", { title: c.title })}
                <span className="ml-2 text-caption font-medium px-1.5 py-0.5 rounded-full bg-white/25">
                  {t("shell.obComingSoon")}
                </span>
              </button>
              <div className="text-caption text-faint">
                {t("conn.managedPausedNote")}
              </div>
            </>
          ) : cloud?.signed_in ? (
            <button className={BTN_ACCENT} onClick={oneClick} disabled={waiting}>
              {waiting ? t("conn.checkBrowser") : t("conn.connectOneClick", { title: c.title })}
            </button>
          ) : (
            <div className="space-y-1.5">
              <div
                className="w-full px-3 py-2 rounded-lg border border-line text-muted text-body font-medium text-center"
                data-testid="inline-cloud-sign-in"
              >
                {t("shell.accountPending")}
              </div>
              <div className="text-caption text-faint">
                {t("conn.cloudBlurb", { title: c.title })}
              </div>
            </div>
          )}
          {!c.managed_paused && cloud?.signed_in && (
            <div className="text-caption text-faint">{t("conn.orManual")}</div>
          )}
        </div>
      )}
      {c.instructions.length > 0 && (
        <ol className="list-decimal pl-4 text-caption text-muted leading-relaxed space-y-1">
          {c.instructions.map((step, i) => (
            <li key={i}>{step}</li>
          ))}
        </ol>
      )}
      {visibleFields.map((f) => (
        <label className="conn-field" key={f.key}>
          <span className="conn-field-label">
            {f.label}
            {!f.required && <em> {t("conn.optional")}</em>}
          </span>
          <input
            data-testid={`conn-field-${c.name}-${f.key}`}
            type={f.secret ? "password" : "text"}
            placeholder={f.placeholder}
            value={values[f.key] || ""}
            spellCheck={false}
            onChange={(e) => setValues({ ...values, [f.key]: e.target.value })}
          />
          {f.help && <span className="conn-field-help">{f.help}</span>}
        </label>
      ))}
      {/* 自动填：服务端认得这个域的服务器 → 直接说用什么；认不出 → 下面那块自己打开。 */}
      {c.autofill && auto && (auto.known || typedAddress) ? (
        <div
          className="text-caption text-muted"
          data-testid="conn-autofill"
        >
          {auto.known ? (
            <>
              {t("conn.serversDetected", {
                imap: `${auto.values.imap_host || ""}:${auto.values.imap_port || ""}`,
                smtp: `${auto.values.smtp_host || ""}:${auto.values.smtp_port || ""}`,
              })}
            </>
          ) : (
            t("conn.serversUnknown", { defaultValue: auto.note })
          )}
        </div>
      ) : null}
      {advancedFields.length > 0 && (
        <>
          <button
            type="button"
            className="text-caption text-muted hover:text-ink"
            data-testid="conn-advanced-toggle"
            onClick={() => setAdvanced(!advanced)}
          >
            {showAdvanced ? t("conn.advancedHide") : t("conn.advancedShow")}
          </button>
          {showAdvanced && (
            <div className="space-y-3" data-testid="conn-advanced">
              {advancedFields.map((f) => (
                <label className="conn-field" key={f.key}>
                  <span className="conn-field-label">{f.label}</span>
                  <input
                    data-testid={`conn-field-${c.name}-${f.key}`}
                    type={f.secret ? "password" : "text"}
                    placeholder={f.placeholder}
                    value={values[f.key] || ""}
                    spellCheck={false}
                    onChange={(e) => setValues({ ...values, [f.key]: e.target.value })}
                  />
                  {f.help && <span className="conn-field-help">{f.help}</span>}
                </label>
              ))}
              <p className="text-caption text-faint">{t("conn.advancedFoot")}</p>
            </div>
          )}
        </>
      )}
      <div>
        <button className={BTN_ACCENT} onClick={submit} disabled={busy}>
          {busy ? t("conn.validating") : t("conn.connect")}
        </button>
      </div>
      {error && <div className="text-caption text-danger">{error}</div>}
    </div>
  );
}
