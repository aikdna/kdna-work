import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  approveChannelPairing,
  CLOUD_CHANGED,
  connectChannel,
  getChannels,
  INBOX_CHANGED,
  probeChannel,
  rejectChannelPairing,
  removeChannel,
  sendChannelTestMessage,
  updateChannelPolicy,
  type Channel,
  type ChannelCatalog,
  type ChannelDmPolicy,
  type ChannelPendingPairing,
  type ChannelProbeResult,
  type ChannelSoulPolicy,
  type ChannelTestResult,
  type ConnectorField,
} from "../../api";
import { ConnectorBadge, ConnectorIcon } from "../../connectors/ConnectorIcon";
import { CHIP_OFF, CHIP_OK, CHIP_WARN, GRP, PILL_ACCENT, PILL_QUIET, ROW } from "../connectors/ui";
import "./ChannelsSection.css";

// Settings ▸ 渠道: first-class two-way chat channels (Feishu / Telegram / Slack).
// Shows only real conversational channels, surfaces pending 8-char pairing approvals at the top,
// communicates zero-public-IP transports honestly, keeps setup to minimal fields + optional proxy,
// and exposes terminal-sovereign per-channel security & Soul KDNA policies once connected.

const INPUT =
  "w-full px-3 py-2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent";

const CHANNEL_BLURB_KEY: Record<string, string> = {
  feishu: "channels.blurbFeishu",
  telegram: "channels.blurbTelegram",
  slack: "channels.blurbSlack",
};

const QUICK_STEP_KEYS: Record<string, readonly [string, string, string]> = {
  feishu: [
    "channels.quickStepFeishu1",
    "channels.quickStepFeishu2",
    "channels.quickStepFeishu3",
  ],
  telegram: [
    "channels.quickStepTelegram1",
    "channels.quickStepTelegram2",
    "channels.quickStepTelegram3",
  ],
  slack: [
    "channels.quickStepSlack1",
    "channels.quickStepSlack2",
    "channels.quickStepSlack3",
  ],
};

const FIELD_COPY_KEYS: Record<string, { label: string; help: string }> = {
  "feishu:app_id": {
    label: "channels.fieldFeishuAppIdLabel",
    help: "channels.fieldFeishuAppIdHelp",
  },
  "feishu:app_secret": {
    label: "channels.fieldFeishuAppSecretLabel",
    help: "channels.fieldFeishuAppSecretHelp",
  },
  "feishu:domain": {
    label: "channels.fieldFeishuDomainLabel",
    help: "channels.fieldFeishuDomainHelp",
  },
  "telegram:bot_token": {
    label: "channels.fieldTelegramBotTokenLabel",
    help: "channels.fieldTelegramBotTokenHelp",
  },
  "slack:bot_token": {
    label: "channels.fieldSlackBotTokenLabel",
    help: "channels.fieldSlackBotTokenHelp",
  },
  "slack:app_token": {
    label: "channels.fieldSlackAppTokenLabel",
    help: "channels.fieldSlackAppTokenHelp",
  },
  "*:allowed_users": {
    label: "channels.fieldAllowedUsersLabel",
    help: "channels.fieldAllowedUsersHelp",
  },
};

function resolveFieldCopy(
  channelName: string,
  f: ConnectorField,
  t: (k: string) => string,
): { label: string; help: string } {
  const entry = FIELD_COPY_KEYS[`${channelName}:${f.key}`] || FIELD_COPY_KEYS[`*:${f.key}`];
  if (entry) {
    return { label: t(entry.label), help: t(entry.help) };
  }
  return { label: f.label, help: f.help };
}

function channelDisplayTitle(c: Pick<Channel, "name" | "title">, t: (k: string) => string): string {
  if (c.name === "feishu" && (!c.title || c.title === "Feishu / Lark")) {
    return t("channels.feishuTitle");
  }
  return c.title;
}

function transportBadgeText(c: Channel, t: (k: string) => string): string | null {
  const mode =
    c.transport_mode ||
    (c.name === "feishu"
      ? "websocket"
      : c.name === "telegram"
        ? "long_polling"
        : c.name === "slack"
          ? "socket_mode"
          : "");
  if (!mode) return null;
  const modeLabel =
    mode === "websocket"
      ? t("channels.transportWebsocket")
      : mode === "long_polling"
        ? t("channels.transportLongPolling")
        : mode === "socket_mode"
          ? t("channels.transportSocketMode")
          : mode;
  const ipLabel =
    c.requires_public_ip === true
      ? t("channels.transportRequiresPublicIp")
      : t("channels.transportNoPublicIp");
  return `${modeLabel} · ${ipLabel}`;
}

function formatPairingCode(raw: string): string {
  const clean = raw.trim().toUpperCase();
  if (/^[A-Z0-9]{8}$/.test(clean)) {
    return `${clean.slice(0, 4)}-${clean.slice(4)}`;
  }
  return clean;
}

function formatExpiryHint(expiresAt: string, t: (k: string, opts?: Record<string, unknown>) => string): string {
  if (!expiresAt) return "";
  const ts = Date.parse(expiresAt);
  if (!Number.isFinite(ts)) return expiresAt;
  const remainingMs = ts - Date.now();
  if (remainingMs <= 0) return t("channels.pairingExpired");
  const minutes = Math.ceil(remainingMs / 60_000);
  if (minutes <= 1) return t("channels.pairingExpiresSoon");
  return t("channels.pairingExpiresInMin", { minutes });
}

export function ChannelsSection() {
  const { t } = useTranslation();
  const [catalog, setCatalog] = useState<ChannelCatalog | null>(null);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(true);
  const reads = useRef(0);
  const [open, setOpen] = useState<string | null>(null);
  const [phase, setPhase] = useState<Record<string, { probe?: ChannelProbeResult; test?: ChannelTestResult }>>({});

  const load = () => {
    const read = ++reads.current;
    setLoading(true);
    setError(false);
    getChannels()
      .then((c) => {
        if (read !== reads.current) return;
        setCatalog(c);
        setError(false);
      })
      .catch(() => {
        if (read === reads.current) setError(true);
      })
      .finally(() => {
        if (read === reads.current) setLoading(false);
      });
  };

  useEffect(() => {
    load();
    const onChanged = () => load();
    window.addEventListener(CLOUD_CHANGED, onChanged);
    window.addEventListener(INBOX_CHANGED, onChanged);
    return () => {
      reads.current++;
      window.removeEventListener(CLOUD_CHANGED, onChanged);
      window.removeEventListener(INBOX_CHANGED, onChanged);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const note = (name: string, patch: { probe?: ChannelProbeResult; test?: ChannelTestResult }) =>
    setPhase((cur) => ({ ...cur, [name]: { ...cur[name], ...patch } }));

  const probe = async (c: Channel) => {
    note(c.name, { probe: undefined, test: undefined });
    const result = await probeChannel(c.name);
    note(c.name, { probe: result });
    load();
  };

  const testMessage = async (c: Channel) => {
    note(c.name, { test: undefined });
    const result = await sendChannelTestMessage(c.name);
    note(c.name, { test: result });
    load();
  };

  if (!catalog) {
    return (
      <div
        className="text-body text-muted"
        role={error ? "alert" : "status"}
        aria-busy={loading}
        data-testid="channels-loading"
      >
        {error ? t("channels.loadFailed") : t("common.loading")}
        {error && (
          <button className="btn" disabled={loading} onClick={load}>
            {t("common.retry")}
          </button>
        )}
      </div>
    );
  }

  const pendingEntries: Array<{ channel: Channel; pairing: ChannelPendingPairing }> = [];
  for (const ch of catalog.channels) {
    for (const pairing of ch.pending_pairings ?? []) {
      pendingEntries.push({ channel: ch, pairing });
    }
  }

  const showStatusStrip = catalog.channels.length > 0 || Boolean(catalog.default_dm_target);
  const dmTargetLabel = catalog.default_dm_target?.label || t("channels.defaultDmFallbackLabel");

  return (
    <div className="channels-surface" data-testid="channels-section" aria-busy={loading}>
      {error && (
        <p role="alert" className="text-body text-muted py-t4" data-testid="channels-refresh-error">
          {t("channels.refreshFailed")}{" "}
          <button className="btn" disabled={loading} onClick={load}>
            {t("common.retry")}
          </button>
        </p>
      )}

      {pendingEntries.length > 0 && (
        <PendingPairingsBanner entries={pendingEntries} onResolved={load} />
      )}

      {showStatusStrip && (
        <div className="channels-status-strip" data-testid="channels-dm-strip">
          <div className="channels-dm-line">
            <span className="channels-dm-dot" aria-hidden="true" />
            <span>{t("channels.defaultDmStrip", { target: dmTargetLabel })}</span>
          </div>
          <p className="channels-sleep-line" data-testid="channels-sleep-notice">
            {t("channels.sleepNotice")}
          </p>
        </div>
      )}

      {!catalog.channels.length && !error && (
        <div className="text-body text-muted py-t4" data-testid="channels-empty">
          <p>{t("channels.empty")}</p>
          <button className="btn" disabled={loading} onClick={load}>
            {t("channels.refreshList")}
          </button>
        </div>
      )}

      {!!catalog.channels.length && (
        <div className={GRP} data-testid="channels-list">
          {catalog.channels.map((c) => (
            <ChannelRow
              key={c.name}
              c={c}
              open={open === c.name}
              onOpen={() => setOpen(open === c.name ? null : c.name)}
              onConnected={async () => {
                setOpen(null);
                load();
                const result = await probeChannel(c.name);
                note(c.name, { probe: result });
                load();
              }}
              onProbe={() => probe(c)}
              onTest={() => testMessage(c)}
              onRemove={async () => {
                await removeChannel(c.name);
                note(c.name, { probe: undefined, test: undefined });
                load();
              }}
              onPolicyUpdated={load}
              phase={phase[c.name] || {}}
            />
          ))}
        </div>
      )}

      {!!catalog.unsupported.length && (
        <details className="channels-more-platforms" data-testid="channels-unsupported-disclosure">
          <summary className="channels-more-summary" data-testid="channels-unsupported-head">
            <span className="channels-more-title">{t("channels.unsupported")}</span>
            <span className="channels-more-note">{t("channels.unsupportedSummary")}</span>
          </summary>
          <div className="channels-more-list" data-testid="channels-unsupported">
            {catalog.unsupported.map((u) => (
              <div
                key={u.name}
                className="channels-more-row"
                data-testid={`channel-unsupported-${u.name}`}
              >
                <span className="min-w-0 flex-1">
                  <span className="font-medium text-caption text-ink">{u.label}</span>
                  <span className="block text-caption text-muted">
                    {t(`channels.reason.${u.reason}`, { defaultValue: u.reason_text })}
                  </span>
                </span>
                {/* No button, ever: a control here would be a promise this product does not keep. */}
                <span className="text-caption text-faint shrink-0">{t("channels.noButton")}</span>
              </div>
            ))}
          </div>
          <div className="channels-more-foot">{t("channels.unsupportedFoot")}</div>
        </details>
      )}
    </div>
  );
}

function PendingPairingsBanner({
  entries,
  onResolved,
}: {
  entries: Array<{ channel: Channel; pairing: ChannelPendingPairing }>;
  onResolved: () => void;
}) {
  const { t } = useTranslation();
  const [busyById, setBusyById] = useState<Record<string, "approve" | "reject">>({});
  const [errorById, setErrorById] = useState<Record<string, string>>({});

  const handleAction = async (
    channelName: string,
    pairing: ChannelPendingPairing,
    action: "approve" | "reject",
  ) => {
    setBusyById((cur) => ({ ...cur, [pairing.id]: action }));
    setErrorById((cur) => {
      const next = { ...cur };
      delete next[pairing.id];
      return next;
    });
    try {
      const result =
        action === "approve"
          ? await approveChannelPairing(channelName, {
              code: pairing.code,
              request_id: pairing.id,
              deliver: true,
            })
          : await rejectChannelPairing(channelName, {
              code: pairing.code,
              request_id: pairing.id,
            });
      if (!result.ok) {
        setErrorById((cur) => ({
          ...cur,
          [pairing.id]: result.message || result.error || t("channels.pairingActionFailed"),
        }));
      } else {
        onResolved();
      }
    } catch {
      setErrorById((cur) => ({
        ...cur,
        [pairing.id]: t("channels.pairingActionFailed"),
      }));
    } finally {
      setBusyById((cur) => {
        const next = { ...cur };
        delete next[pairing.id];
        return next;
      });
    }
  };

  return (
    <section
      className="channels-pairing-banner"
      aria-label={t("channels.pairingBannerTitle", { count: entries.length })}
      data-testid="channels-pending-pairings"
    >
      <div className="channels-pairing-head">
        <div className="channels-pairing-title">
          <span className="channels-pairing-dot" aria-hidden="true" />
          <span>{t("channels.pairingBannerTitle", { count: entries.length })}</span>
        </div>
        <p className="channels-pairing-hint">{t("channels.pairingBannerHint")}</p>
      </div>
      <div className="channels-pairing-list">
        {entries.map(({ channel, pairing }) => {
          const busy = busyById[pairing.id];
          const err = errorById[pairing.id];
          const channelLabel = channelDisplayTitle(channel, t);
          const expiry = formatExpiryHint(pairing.expires_at, t);
          return (
            <div
              key={`${channel.name}:${pairing.id}`}
              className="channels-pairing-item"
              data-testid={`pairing-request-${pairing.id}`}
            >
              <div className="channels-pairing-top">
                <div className="channels-pairing-sender">
                  <span
                    className="channels-pairing-channel-badge"
                    data-testid={`pairing-channel-${pairing.id}`}
                  >
                    <ConnectorIcon connector={channel} size={13} title={channelLabel} />
                    <span>{channelLabel}</span>
                  </span>
                  <span className="channels-pairing-sender-name">
                    {pairing.sender_name || pairing.sender_id}
                  </span>
                  {pairing.sender_name && pairing.sender_id && pairing.sender_id !== pairing.sender_name && (
                    <span className="channels-pairing-sender-id">{pairing.sender_id}</span>
                  )}
                </div>
                {expiry && (
                  <span className="channels-pairing-expiry" data-testid={`pairing-expiry-${pairing.id}`}>
                    {expiry}
                  </span>
                )}
              </div>

              <div className="channels-pairing-body">
                <div className="channels-pairing-code-wrap">
                  <span className="channels-pairing-code-label">{t("channels.pairingCodeLabel")}</span>
                  <code className="channels-pairing-code" data-testid={`pairing-code-${pairing.id}`}>
                    {formatPairingCode(pairing.code)}
                  </code>
                </div>
                <div className="channels-pairing-actions">
                  <button
                    type="button"
                    className="channels-pairing-approve"
                    data-testid={`pairing-approve-${pairing.id}`}
                    disabled={Boolean(busy)}
                    onClick={() => void handleAction(channel.name, pairing, "approve")}
                  >
                    {busy === "approve" ? t("channels.pairingApproving") : t("channels.pairingApprove")}
                  </button>
                  <button
                    type="button"
                    className="channels-pairing-reject"
                    data-testid={`pairing-reject-${pairing.id}`}
                    disabled={Boolean(busy)}
                    onClick={() => void handleAction(channel.name, pairing, "reject")}
                  >
                    {busy === "reject" ? t("channels.pairingRejecting") : t("channels.pairingReject")}
                  </button>
                </div>
              </div>

              {pairing.preview && (
                <p className="channels-pairing-preview" data-testid={`pairing-preview-${pairing.id}`}>
                  “{pairing.preview}”
                </p>
              )}
              {err && (
                <p className="channels-pairing-error" role="alert" data-testid={`pairing-error-${pairing.id}`}>
                  {err}
                </p>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}

function StatusLight({ c }: { c: Channel }) {
  const { t } = useTranslation();
  if (c.status === "disconnected") {
    const label =
      c.inbound_status === "unavailable"
        ? t("channels.inboundUnavailable", { defaultValue: c.status_reason_text })
        : c.status_reason === "inbound_not_listening"
          ? t("channels.inboundNotListening", { defaultValue: c.status_reason_text })
          : t("channels.statusDisconnected");
    return (
      <span className={CHIP_OFF} data-testid={`channel-status-${c.name}`}>
        {label}
      </span>
    );
  }
  if (c.status === "needs_reauth") {
    return (
      <span
        className={CHIP_WARN}
        data-testid={`channel-status-${c.name}`}
        title={c.status_reason_text || undefined}
      >
        {t("channels.statusNeedsReauth")}
        {c.status_reason ? ` · ${c.status_reason}` : ""}
      </span>
    );
  }
  const who = c.identity?.trim();
  return (
    <span
      className={c.status === "connected" ? CHIP_OK : CHIP_WARN}
      data-testid={`channel-status-${c.name}`}
    >
      {c.status === "connected"
        ? who
          ? t("channels.statusConnected", { who })
          : t("channels.statusConnectedBare")
        : who
          ? t("channels.statusConnectedUnverified", { who })
          : t("channels.statusConnectedUnverifiedBare")}
    </span>
  );
}

function ChannelRow({
  c,
  open,
  onOpen,
  onConnected,
  onProbe,
  onTest,
  onRemove,
  onPolicyUpdated,
  phase,
}: {
  c: Channel;
  open: boolean;
  onOpen: () => void;
  onConnected: (identity: string) => void;
  onProbe: () => void;
  onTest: () => void;
  onRemove: () => void;
  onPolicyUpdated: () => void;
  phase: { probe?: ChannelProbeResult; test?: ChannelTestResult };
}) {
  const { t } = useTranslation();
  const configured = c.configured ?? c.connected;
  const receiveUnavailable = c.inbound_status === "unavailable";
  const displayTitle = channelDisplayTitle(c, t);
  const transportBadge = transportBadgeText(c, t);
  const blurbKey = CHANNEL_BLURB_KEY[c.name];
  const blurb = receiveUnavailable
    ? t("channels.reason.inbound_unavailable", { defaultValue: c.status_reason_text })
    : blurbKey
      ? t(blurbKey)
      : c.blurb;
  const canOpenWizard = !configured || c.status === "needs_reauth";

  return (
    <div data-testid={`channel-${c.name}`}>
      <div className={ROW}>
        <ConnectorBadge connector={c} size={34} title={displayTitle} />
        <span className="min-w-0 flex-1">
          <span className="channels-title-row">
            <span className="font-medium text-body">{displayTitle}</span>
            {transportBadge && (
              <span className="channels-transport-badge" data-testid={`channel-transport-${c.name}`}>
                {transportBadge}
              </span>
            )}
            {!c.connected && c.identity && (
              <span className="text-caption text-muted">{c.identity}</span>
            )}
          </span>
          <span className="block text-caption text-muted">{blurb}</span>
        </span>
        <StatusLight c={c} />
        <span className="channels-row-actions">
          {configured ? (
            <>
              {c.status === "needs_reauth" && (
                <button
                  type="button"
                  className={PILL_ACCENT}
                  data-testid={`channel-reconnect-${c.name}`}
                  onClick={onOpen}
                >
                  {t("channels.reconnect")}
                </button>
              )}
              <button
                type="button"
                className={PILL_ACCENT}
                data-testid={`channel-test-${c.name}`}
                onClick={onTest}
              >
                {t("channels.sendTest")}
              </button>
              <button
                type="button"
                className={PILL_QUIET}
                data-testid={`channel-probe-${c.name}`}
                onClick={onProbe}
              >
                {t("channels.probe")}
              </button>
              <button
                type="button"
                className="text-caption text-faint hover:text-danger shrink-0"
                data-testid={`channel-remove-${c.name}`}
                onClick={onRemove}
              >
                {t("channels.disconnect")}
              </button>
            </>
          ) : (
            <button
              type="button"
              className={PILL_ACCENT}
              data-testid={`channel-connect-${c.name}`}
              onClick={onOpen}
            >
              {receiveUnavailable ? t("channels.configureOutbound") : t("channels.connect")}
            </button>
          )}
        </span>
      </div>

      {phase.probe && (
        <div
          className={"px-t4 pb-t2 text-caption " + (phase.probe.ok ? "text-ok" : "text-danger")}
          data-testid={`channel-probe-result-${c.name}`}
        >
          {phase.probe.ok ? (
            t("channels.probeOk", { who: phase.probe.identity || "?" })
          ) : (
            <>
              {t(`channels.reason.${phase.probe.reason}`, {
                defaultValue: phase.probe.message,
                where: c.setup_url,
                status: phase.probe.status ?? "?",
              })}
              {phase.probe.detail && (
                <span className="block text-faint">
                  {t("channels.serviceSaid", { detail: phase.probe.detail })}
                </span>
              )}
            </>
          )}
        </div>
      )}

      {phase.test && (
        <div
          className={"px-t4 pb-t2 text-caption " + (phase.test.ok ? "text-ok" : "text-danger")}
          data-testid={`channel-test-result-${c.name}`}
        >
          {phase.test.ok ? (
            t(c.connected ? "channels.testOk" : "channels.testSent", {
              target: phase.test.target || "",
            })
          ) : (
            <>
              {t(`channels.reason.${phase.test.reason}`, {
                defaultValue: phase.test.message || phase.test.error || "",
                where: c.setup_url,
                status: phase.test.status ?? "?",
              })}
              {phase.test.detail && phase.test.detail !== phase.test.message && (
                <span className="block text-faint">
                  {t("channels.serviceSaid", { detail: phase.test.detail })}
                </span>
              )}
            </>
          )}
        </div>
      )}

      {c.connected && <ChannelPolicyBar c={c} onUpdated={onPolicyUpdated} />}

      {open && canOpenWizard && <ConnectWizard c={c} onConnected={onConnected} />}
    </div>
  );
}

function ChannelPolicyBar({ c, onUpdated }: { c: Channel; onUpdated: () => void }) {
  const { t } = useTranslation();
  const [dmPolicy, setDmPolicy] = useState<ChannelDmPolicy>(c.dm_policy ?? "pairing");
  const [soulPolicy, setSoulPolicy] = useState<ChannelSoulPolicy>(c.soul_policy ?? "local_soul");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setDmPolicy(c.dm_policy ?? "pairing");
  }, [c.dm_policy]);

  useEffect(() => {
    setSoulPolicy(c.soul_policy ?? "local_soul");
  }, [c.soul_policy]);

  const changeDmPolicy = async (next: ChannelDmPolicy) => {
    if (next === dmPolicy || saving) return;
    const prev = dmPolicy;
    setDmPolicy(next);
    setSaving(true);
    setError(null);
    try {
      const res = await updateChannelPolicy(c.name, { dm_policy: next });
      if (!res.ok) {
        setDmPolicy(prev);
        setError(res.message || res.error || t("channels.policySaveFailed"));
      } else {
        onUpdated();
      }
    } catch {
      setDmPolicy(prev);
      setError(t("channels.policySaveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const changeSoulPolicy = async (next: ChannelSoulPolicy) => {
    if (next === soulPolicy || saving) return;
    const prev = soulPolicy;
    setSoulPolicy(next);
    setSaving(true);
    setError(null);
    try {
      const res = await updateChannelPolicy(c.name, { soul_policy: next });
      if (!res.ok) {
        setSoulPolicy(prev);
        setError(res.message || res.error || t("channels.policySaveFailed"));
      } else {
        onUpdated();
      }
    } catch {
      setSoulPolicy(prev);
      setError(t("channels.policySaveFailed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="channels-policy-bar" data-testid={`channel-policy-${c.name}`}>
      <div className="channels-policy-row">
        <div className="channels-policy-group">
          <span className="channels-policy-label">{t("channels.policySecurityLabel")}</span>
          <div className="channels-seg" role="group" aria-label={t("channels.policySecurityLabel")}>
            <button
              type="button"
              className={"channels-seg-btn" + (dmPolicy === "pairing" ? " is-active" : "")}
              aria-pressed={dmPolicy === "pairing"}
              data-testid={`channel-dm-policy-pairing-${c.name}`}
              disabled={saving}
              onClick={() => void changeDmPolicy("pairing")}
            >
              {t("channels.policyDmPairing")}
            </button>
            <button
              type="button"
              className={"channels-seg-btn" + (dmPolicy === "allowlist" ? " is-active" : "")}
              aria-pressed={dmPolicy === "allowlist"}
              data-testid={`channel-dm-policy-allowlist-${c.name}`}
              disabled={saving}
              onClick={() => void changeDmPolicy("allowlist")}
            >
              {t("channels.policyDmAllowlist")}
            </button>
          </div>
        </div>

        <div className="channels-policy-group">
          <span className="channels-policy-label">{t("channels.policySoulLabel")}</span>
          <div className="channels-seg" role="group" aria-label={t("channels.policySoulLabel")}>
            <button
              type="button"
              className={"channels-seg-btn" + (soulPolicy === "local_soul" ? " is-active" : "")}
              aria-pressed={soulPolicy === "local_soul"}
              data-testid={`channel-soul-policy-local-${c.name}`}
              disabled={saving}
              onClick={() => void changeSoulPolicy("local_soul")}
            >
              {t("channels.policySoulLocal")}
            </button>
            <button
              type="button"
              className={"channels-seg-btn" + (soulPolicy === "mute_soul" ? " is-active" : "")}
              aria-pressed={soulPolicy === "mute_soul"}
              data-testid={`channel-soul-policy-mute-${c.name}`}
              disabled={saving}
              onClick={() => void changeSoulPolicy("mute_soul")}
            >
              {t("channels.policySoulMute")}
            </button>
          </div>
        </div>
      </div>

      <p className="channels-soul-note" data-testid={`channel-soul-note-${c.name}`}>
        {soulPolicy === "mute_soul" ? t("channels.policySoulNoteMute") : t("channels.policySoulNoteLocal")}
      </p>
      {error && (
        <p className="channels-policy-error" role="alert" data-testid={`channel-policy-error-${c.name}`}>
          {error}
        </p>
      )}
    </div>
  );
}

function ConnectWizard({ c, onConnected }: { c: Channel; onConnected: (identity: string) => void }) {
  const { t } = useTranslation();
  const receiveUnavailable = c.inbound_status === "unavailable";
  const displayTitle = channelDisplayTitle(c, t);
  const [values, setValues] = useState<Record<string, string>>({});
  const [advanced, setAdvanced] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorDetail, setErrorDetail] = useState<string | null>(null);
  const firstRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    firstRef.current?.focus();
  }, []);

  const quickStepKeys = QUICK_STEP_KEYS[c.name];
  const telegramProxyField: ConnectorField | null =
    c.name === "telegram" && !c.required_fields.some((f) => f.key === "proxy_url")
      ? {
          key: "proxy_url",
          label: t("channels.proxyUrlLabel"),
          secret: false,
          required: false,
          placeholder: t("channels.proxyUrlPlaceholder"),
          help: t("channels.proxyUrlHelp"),
        }
      : null;
  const advancedFields = telegramProxyField
    ? c.optional_fields.filter((f) => f.key !== "proxy_url")
    : c.optional_fields;

  const required = c.required_fields.filter((f) => !values[f.key]?.trim());
  const submit = async () => {
    if (required.length) return;
    setBusy(true);
    setError(null);
    setErrorDetail(null);
    const payload: Record<string, string> = {};
    for (const [key, raw] of Object.entries(values)) {
      const trimmed = raw.trim();
      if (trimmed) payload[key] = trimmed;
    }
    const result = await connectChannel(c.name, payload);
    setBusy(false);
    if (result.ok) onConnected(result.account || "");
    else {
      setError(
        t(`channels.reason.${result.reason || "unknown"}`, {
          defaultValue: result.message || result.error || t("channels.connectFailed"),
          where: c.setup_url,
          status: result.status ?? "?",
        }),
      );
      setErrorDetail(result.detail && result.detail !== result.error ? result.detail : null);
    }
  };

  return (
    <form
      className="px-t4 pb-t3 pt-t2 space-y-t2 bg-paper/40 border-t border-line"
      data-testid={`channel-wizard-${c.name}`}
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      {quickStepKeys ? (
        <div className="channels-quick-steps" data-testid={`channel-quick-steps-${c.name}`}>
          <span className="channels-quick-steps-head">{t("channels.quickStepsTitle")}</span>
          <ol className="channels-quick-steps-list" data-testid={`channel-steps-${c.name}`}>
            {quickStepKeys.map((key, idx) => (
              <li key={key} className="channels-quick-step">
                <span className="channels-quick-step-num" aria-hidden="true">
                  {idx + 1}
                </span>
                <span>{t(key)}</span>
              </li>
            ))}
          </ol>
        </div>
      ) : (
        c.instructions.length > 0 && (
          <ol
            className="list-decimal pl-4 text-caption text-muted space-y-t1"
            data-testid={`channel-steps-${c.name}`}
          >
            {c.instructions.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ol>
        )
      )}

      {c.setup_url && (
        <a
          className="inline-block text-caption text-accent underline underline-offset-2"
          href={c.setup_url}
          target="_blank"
          rel="noreferrer"
          data-testid={`channel-setup-link-${c.name}`}
        >
          {t("channels.openSetup", { url: c.setup_url })}
        </a>
      )}

      {c.required_fields.map((f, i) => {
        const copy = resolveFieldCopy(c.name, f, t);
        return (
          <label key={f.key} className="block">
            <span className="block text-caption font-medium text-ink">{copy.label}</span>
            <input
              ref={i === 0 ? firstRef : undefined}
              className={INPUT}
              data-testid={`channel-field-${c.name}-${f.key}`}
              type={f.secret ? "password" : "text"}
              autoComplete="off"
              spellCheck={false}
              placeholder={f.placeholder}
              value={values[f.key] || ""}
              onChange={(e) => setValues((v) => ({ ...v, [f.key]: e.target.value }))}
            />
            {copy.help && <span className="block text-caption text-faint">{copy.help}</span>}
          </label>
        );
      })}

      {telegramProxyField && (
        <label key={telegramProxyField.key} className="block">
          <span className="block text-caption font-medium text-ink">{telegramProxyField.label}</span>
          <input
            className={INPUT}
            data-testid={`channel-field-${c.name}-${telegramProxyField.key}`}
            type="text"
            autoComplete="off"
            spellCheck={false}
            placeholder={telegramProxyField.placeholder}
            value={values[telegramProxyField.key] || ""}
            onChange={(e) => setValues((v) => ({ ...v, [telegramProxyField.key]: e.target.value }))}
          />
          {telegramProxyField.help && (
            <span className="block text-caption text-faint">{telegramProxyField.help}</span>
          )}
        </label>
      )}

      <button
        type="submit"
        className={PILL_ACCENT + " w-full !py-2"}
        disabled={busy || required.length > 0}
        data-testid={`channel-submit-${c.name}`}
      >
        {busy
          ? t("channels.connecting")
          : receiveUnavailable
            ? t("common.save")
            : t("channels.connectAction", { title: displayTitle })}
      </button>

      {error && (
        <div className="text-caption text-danger" data-testid={`channel-error-${c.name}`}>
          {error}
          {errorDetail && (
            <span className="block text-faint">
              {t("channels.serviceSaid", { detail: errorDetail })}
            </span>
          )}
        </div>
      )}

      <button
        type="button"
        className="text-caption text-muted hover:text-ink"
        data-testid={`channel-advanced-toggle-${c.name}`}
        onClick={() => setAdvanced(!advanced)}
      >
        {advanced ? t("channels.advancedHide") : t("channels.advancedShow")}
      </button>

      {advanced && (
        <div className="space-y-t2" data-testid={`channel-advanced-${c.name}`}>
          {advancedFields.map((f) => {
            const copy = resolveFieldCopy(c.name, f, t);
            return (
              <label key={f.key} className="block">
                <span className="block text-caption font-medium text-ink">{copy.label}</span>
                <input
                  className={INPUT}
                  data-testid={`channel-field-${c.name}-${f.key}`}
                  type={f.secret ? "password" : "text"}
                  autoComplete="off"
                  spellCheck={false}
                  placeholder={f.placeholder}
                  value={values[f.key] || ""}
                  onChange={(e) => setValues((v) => ({ ...v, [f.key]: e.target.value }))}
                />
                {copy.help && <span className="block text-caption text-faint">{copy.help}</span>}
              </label>
            );
          })}
          <p className="text-caption text-faint">{t("channels.advancedFoot")}</p>
          {c.docs && (
            <p className="text-caption text-faint" data-testid={`channel-docs-${c.name}`}>
              {t("channels.docs", { path: c.docs })}
            </p>
          )}
        </div>
      )}

      {!receiveUnavailable && (
        <p className="text-caption text-faint" data-testid={`channel-learn-note-${c.name}`}>
          {t("channels.learnNote")}
        </p>
      )}
    </form>
  );
}
