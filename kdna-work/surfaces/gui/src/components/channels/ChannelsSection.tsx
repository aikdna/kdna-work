import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  CLOUD_CHANGED,
  connectChannel,
  getChannels,
  INBOX_CHANGED,
  probeChannel,
  removeChannel,
  sendChannelTestMessage,
  type Channel,
  type ChannelProbeResult,
  type ChannelTestResult,
  type UnsupportedChannel,
} from "../../api";
import { ConnectorBadge } from "../../connectors/ConnectorIcon";
import { CHIP_OFF, CHIP_OK, CHIP_WARN, FOOT, GRP, GRP_H, PILL_ACCENT, PILL_QUIET, ROW } from "../connectors/ui";

// Settings ▸ 渠道 (渠道面 2026-09-20; Owner ask「确保用户能快速配置、一定不能复杂」).
//
// This page exists because "let it talk to me on Telegram" used to mean scrolling a 40-row list of
// tools for a chat platform. It shows ONLY channels that can hold a conversation (`channels=True`
// AND `two_way=True` in the descriptors), generates every field and sentence from the server, and
// gives every channel exactly three actions: connect, probe, 试聊. The names users look for but
// that cannot talk yet are listed with a ⌀ and NOTHING to click.
//
// The whole shape of the flow (design §3.2/§3.3):
//   click 连接 → paste ONE token → Enter (the field submits the form) → click 发一条测试消息.
// No employee/session/inbox picker anywhere in it: the default inbox owns delivery, and the
// advanced knobs (allow-list, binding) stay folded.

const INPUT =
  "w-full px-3 py-2 rounded-tok border border-line bg-paper text-body text-ink outline-none focus:border-accent";

export function ChannelsSection() {
  const { t } = useTranslation();
  const [catalog, setCatalog] = useState<{ channels: Channel[]; unsupported: UnsupportedChannel[] } | null>(null);
  const [error, setError] = useState(false), [loading, setLoading] = useState(true);
  const reads = useRef(0);
  const [open, setOpen] = useState<string | null>(null); // the channel whose wizard is expanded
  const [phase, setPhase] = useState<Record<string, { probe?: ChannelProbeResult; test?: ChannelTestResult }>>({});

  const load = () => {
    const read = ++reads.current;
    setLoading(true); setError(false);
    getChannels()
      .then((c) => {
        if (read !== reads.current) return;
        setCatalog(c);
        setError(false);
      })
      .catch(() => { if (read === reads.current) setError(true); })
      .finally(() => { if (read === reads.current) setLoading(false); });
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
      <div className="text-body text-muted" role={error ? "alert" : "status"} aria-busy={loading} data-testid="channels-loading">
        {error ? t("channels.loadFailed") : t("common.loading")}
        {error && <button className="btn" disabled={loading} onClick={load}>{t("common.retry")}</button>}
      </div>
    );
  }

  return (
    <div data-testid="channels-section" aria-busy={loading}>
      {error && <p role="alert" className="text-body text-muted py-t4" data-testid="channels-refresh-error">
        {t("channels.refreshFailed")} <button className="btn" disabled={loading} onClick={load}>{t("common.retry")}</button>
      </p>}
      {!catalog.channels.length && !error && <div className="text-body text-muted py-t4" data-testid="channels-empty">
        <p>{t("channels.empty")}</p>
        <button className="btn" disabled={loading} onClick={load}>{t("channels.refreshList")}</button>
      </div>}

      {!!catalog.channels.length && <div className={GRP} data-testid="channels-list">
        {catalog.channels.map((c) => (
          <ChannelRow
            key={c.name}
            c={c}
            open={open === c.name}
            onOpen={() => setOpen(open === c.name ? null : c.name)}
            onConnected={async () => {
              setOpen(null);
              load();
              // Connected is not the same as verified: run the probe immediately so the light
              // shows a real API answer rather than "a form was submitted".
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
            phase={phase[c.name] || {}}
          />
        ))}
      </div>}

      {!!catalog.unsupported.length && <><div className={GRP_H} data-testid="channels-unsupported-head">
        {t("channels.unsupported")}
      </div>
      <div className={GRP} data-testid="channels-unsupported">
        {catalog.unsupported.map((u) => (
          <div key={u.name} className={ROW} data-testid={`channel-unsupported-${u.name}`}>
            <span className="w-[34px] text-center text-muted" aria-hidden="true">
              ⌀
            </span>
            <span className="min-w-0 flex-1">
              <span className="font-medium text-body">{u.label}</span>
              <span className="block text-caption text-muted">
                {t(`channels.reason.${u.reason}`, { defaultValue: u.reason_text })}
              </span>
            </span>
            {/* No button, ever: a control here would be a promise this product does not keep. */}
            <span className="text-caption text-faint shrink-0">{t("channels.noButton")}</span>
          </div>
        ))}
      </div>
      <div className={FOOT}>{t("channels.unsupportedFoot")}</div></>}
    </div>
  );
}

function StatusLight({ c }: { c: Channel }) {
  const { t } = useTranslation();
  if (c.status === "disconnected") {
    const label = c.inbound_status === "unavailable"
      ? t("channels.inboundUnavailable", { defaultValue: c.status_reason_text })
      : c.status_reason === "inbound_not_listening"
        ? t("channels.inboundNotListening", { defaultValue: c.status_reason_text })
        : t("channels.statusDisconnected");
    return <span className={CHIP_OFF} data-testid={`channel-status-${c.name}`}>{label}</span>;
  }
  if (c.status === "needs_reauth") {
    return (
      <span
        className={CHIP_WARN}
        data-testid={`channel-status-${c.name}`}
        // The light, the probe button and the CLI all name the failure with the SAME code; the
        // sentence behind it (with the next step in it) is one hover away.
        title={c.status_reason_text || undefined}
      >
        {t("channels.statusNeedsReauth")}
        {c.status_reason ? ` · ${c.status_reason}` : ""}
      </span>
    );
  }
  const who = c.identity || t("channels.unknownIdentity");
  // "connected, never checked" is a distinct, honest state — not a green light.
  return (
    <span
      className={c.status === "connected" ? CHIP_OK : CHIP_WARN}
      data-testid={`channel-status-${c.name}`}
    >
      {c.status === "connected"
        ? t("channels.statusConnected", { who })
        : t("channels.statusConnectedUnverified", { who })}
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
  phase,
}: {
  c: Channel;
  open: boolean;
  onOpen: () => void;
  onConnected: (identity: string) => void;
  onProbe: () => void;
  onTest: () => void;
  onRemove: () => void;
  phase: { probe?: ChannelProbeResult; test?: ChannelTestResult };
}) {
  const { t } = useTranslation();
  const configured = c.configured ?? c.connected;
  const receiveUnavailable = c.inbound_status === "unavailable";
  const blurb = receiveUnavailable
    ? t("channels.reason.inbound_unavailable", { defaultValue: c.status_reason_text })
    : c.blurb;
  return (
    <div data-testid={`channel-${c.name}`}>
      <div className={ROW}>
        <ConnectorBadge connector={c} size={34} title={c.title} />
        <span className="min-w-0 flex-1">
          <span className="font-medium text-body">{c.title}</span>
          {!c.connected && c.identity && <span className="ml-t2 text-caption text-muted">{c.identity}</span>}
          <span className="block text-caption text-muted">{blurb}</span>
        </span>
        <StatusLight c={c} />
        {configured ? (
          <>
            <button
              className={PILL_ACCENT}
              data-testid={`channel-test-${c.name}`}
              onClick={onTest}
            >
              {t("channels.sendTest")}
            </button>
            <button
              className={PILL_QUIET}
              data-testid={`channel-probe-${c.name}`}
              onClick={onProbe}
            >
              {t("channels.probe")}
            </button>
            <button
              className="text-caption text-faint hover:text-danger shrink-0"
              data-testid={`channel-remove-${c.name}`}
              onClick={onRemove}
            >
              {t("channels.disconnect")}
            </button>
          </>
        ) : (
          <button className={PILL_ACCENT} data-testid={`channel-connect-${c.name}`} onClick={onOpen}>
            {receiveUnavailable ? t("channels.configureOutbound") : t("channels.connect")}
          </button>
        )}
      </div>

      {phase.probe && (
        <div
          className={"px-t4 pb-t2 text-caption " + (phase.probe.ok ? "text-ok" : "text-danger")}
          data-testid={`channel-probe-result-${c.name}`}
        >
          {phase.probe.ok
            ? t("channels.probeOk", { who: phase.probe.identity || "?" })
            : <>
                {/* The headline is the server's NAMED reason (the same sentence the CLI prints),
                    filled with this channel's credential page and the real HTTP status. The
                    provider's own words come after it, labelled — never as the message. */}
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
              </>}
        </div>
      )}
      {phase.test && (
        <div
          className={"px-t4 pb-t2 text-caption " + (phase.test.ok ? "text-ok" : "text-danger")}
          data-testid={`channel-test-result-${c.name}`}
        >
          {phase.test.ok
            ? t(c.connected ? "channels.testOk" : "channels.testSent", { target: phase.test.target || "" })
            : <>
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
              </>}
        </div>
      )}

      {open && !configured && <ConnectWizard c={c} onConnected={onConnected} />}
    </div>
  );
}

// Step 1 of two: the REQUIRED fields only, the copyable "how to get it" lines, the official link,
// and everything else folded. Submitting is `Enter` in the token box — the form's only button is
// the same field's submit, so connecting costs one paste and one keystroke.
function ConnectWizard({ c, onConnected }: { c: Channel; onConnected: (identity: string) => void }) {
  const { t } = useTranslation();
  const receiveUnavailable = c.inbound_status === "unavailable";
  const [values, setValues] = useState<Record<string, string>>({});
  const [advanced, setAdvanced] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorDetail, setErrorDetail] = useState<string | null>(null);
  const firstRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    firstRef.current?.focus();
  }, []);

  const required = c.required_fields.filter((f) => !values[f.key]?.trim());
  const submit = async () => {
    if (required.length) return; // the button stays disabled until the required fields are filled
    setBusy(true);
    setError(null);
    setErrorDetail(null);
    const result = await connectChannel(c.name, values);
    setBusy(false);
    if (result.ok) onConnected(result.account || "");
    else {
      // 连接失败也要说人话：服务端给了具名原因就用那句（和 CLI 打印的是同一份文案），
      // 只有拿不到原因时才回落到服务端原文。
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
      className="px-t4 pb-t3 pt-t1 space-y-t2 bg-paper/40"
      data-testid={`channel-wizard-${c.name}`}
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <ol className="list-decimal pl-4 text-caption text-muted space-y-t1" data-testid={`channel-steps-${c.name}`}>
        {c.instructions.map((line, i) => (
          <li key={i}>{line}</li>
        ))}
      </ol>
      {c.setup_url && (
        <a
          className="text-caption text-accent underline underline-offset-2"
          href={c.setup_url}
          target="_blank"
          rel="noreferrer"
          data-testid={`channel-setup-link-${c.name}`}
        >
          {t("channels.openSetup", { url: c.setup_url })}
        </a>
      )}

      {c.required_fields.map((f, i) => (
        <label key={f.key} className="block">
          <span className="block text-caption font-medium text-ink">{f.label}</span>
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
          {f.help && <span className="block text-caption text-faint">{f.help}</span>}
        </label>
      ))}

      <button
        type="submit"
        className={PILL_ACCENT + " w-full !py-2"}
        disabled={busy || required.length > 0}
        data-testid={`channel-submit-${c.name}`}
      >
        {busy ? t("channels.connecting") : receiveUnavailable ? t("common.save") : t("channels.connectAction", { title: c.title })}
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

      {/* 默认零决策 = nothing here is required. The allow-list is learned from the first message;
          binding an employee/session is a Connectors/Inbox concern, not a step in this wizard. */}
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
          {c.optional_fields.map((f) => (
            <label key={f.key} className="block">
              <span className="block text-caption font-medium text-ink">{f.label}</span>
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
              {f.help && <span className="block text-caption text-faint">{f.help}</span>}
            </label>
          ))}
          <p className="text-caption text-faint">{t("channels.advancedFoot")}</p>
          {c.docs && (
            <p className="text-caption text-faint" data-testid={`channel-docs-${c.name}`}>
              {t("channels.docs", { path: c.docs })}
            </p>
          )}
        </div>
      )}
      {!receiveUnavailable && <p className="text-caption text-faint" data-testid={`channel-learn-note-${c.name}`}>
        {t("channels.learnNote")}
      </p>}
    </form>
  );
}
