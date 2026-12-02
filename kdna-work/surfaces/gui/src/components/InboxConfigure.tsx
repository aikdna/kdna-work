import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  getConnectors,
  getDmRoute,
  getInboxRouting,
  getRecentChannels,
  getSessions,
  getSubscriptions,
  getUnrouted,
  setDmRoute,
  setInboxBinding,
  subscribeChannel,
  unsubscribeChannel,
  INBOX_CHANGED,
} from "../api";
import { ChannelPicker } from "./SubscriptionsChip";
import { Icon } from "./Icon";
import { AsyncNote } from "./AsyncState";

// Inbox ▸ Configure (UX-DECISIONS §28): the former Connectors ▸ "Messaging routing" page,
// relocated whole — where inbox items go out (mirror channel), how inbound messages reach
// sessions (DM route, channel subscriptions), and the Unrouted dead-letter. Moving it here
// also deleted a duplication: the mirror channel used to be editable BOTH on this page and
// via an inline configurator on the Inbox list.
const CARD = "rounded-tokcard border border-line bg-panel";
const SELECT = "px-2.5 py-1.5 rounded-lg border border-line bg-paper text-body text-ink";
const BTN_ACCENT_SM = "text-caption px-2.5 py-1 rounded-md bg-accent text-white disabled:opacity-50";

interface InboxRead<T> {
  data: T | undefined;
  loading: boolean;
  failed: boolean;
}

// Undefined means unread; a successful empty array/null is a different state.
// Refresh failures keep the last confirmed data, and older requests cannot
// replace a newer refresh. Local edit drafts never live in this read state.
function useInboxRead<T>(read: () => Promise<T>) {
  const [state, setState] = useState<InboxRead<T>>({ data: undefined, loading: true, failed: false });
  const request = useRef(0);
  const reload = useCallback(async () => {
    const ticket = ++request.current;
    setState(previous => ({ ...previous, loading: true, failed: false }));
    try {
      const data = await read();
      if (ticket === request.current) setState({ data, loading: false, failed: false });
    } catch {
      if (ticket === request.current) setState(previous => ({ ...previous, loading: false, failed: true }));
    }
  }, [read]);
  useEffect(() => {
    void reload();
    const onInbox = () => { void reload(); };
    window.addEventListener(INBOX_CHANGED, onInbox);
    return () => {
      request.current += 1;
      window.removeEventListener(INBOX_CHANGED, onInbox);
    };
  }, [reload]);
  return { ...state, reload };
}

function InboxReadNotice({ reads, onRetry, testId }: {
  reads: InboxRead<unknown>[];
  onRetry: () => void;
  testId: string;
}) {
  if (reads.some(read => read.failed)) return <AsyncNote kind="error" onRetry={onRetry} testId={`${testId}-error`} />;
  if (reads.some(read => read.loading)) return <AsyncNote kind="loading" testId={`${testId}-loading`} />;
  return null;
}

export function InboxConfigure() {
  const { t } = useTranslation();
  return (
    <div data-testid="inbox-configure">
      <div className="inbox-config-grid mb-4">
        <InboxRoutingCard />
        <DmRouteCard />
      </div>
      <SubscriptionsCard />
      {/* Unrouted = delivery FAILURES ("messages that never reached you"), so it lives with
          the Inbox now (§28; previously with routing under Connectors, §26). */}
      <div className="mt-6" data-testid="unrouted-section">
        <h3 className="text-body font-semibold mb-1">{t("inbox.cfgUnrouted")}</h3>
        <p className="text-caption text-muted mb-3">
          {t("inbox.cfgUnroutedSub")}
        </p>
        <UnroutedTable />
      </div>
    </div>
  );
}

// Where an Unattended session's approvals/questions get mirrored as interactive buttons. Targets
// the "default" route (sessions fall back to it); pick a channel separate from any you subscribe to.
function InboxRoutingCard() {
  const { t } = useTranslation();
  const recentRead = useInboxRead(getRecentChannels);
  const connectorsRead = useInboxRead(getConnectors);
  const routingRead = useInboxRead(getInboxRouting);
  const recent = recentRead.data ?? [];
  const connectors = connectorsRead.data ?? [];
  const def = routingRead.data?.find(binding => binding.name === "default");
  const target = def?.channel ? `${def.channel}:${def.target}` : "";
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);

  const load = () => {
    void recentRead.reload();
    void connectorsRead.reload();
    void routingRead.reload();
  };

  const save = async () => {
    const addr = draft.trim();
    if (!addr || slackOwnerUnknown || missingSlackOwner) return;
    // "slack:C0123" → channel="slack", target="C0123"; a bare id assumes slack.
    const [platform, id] = addr.includes(":") ? addr.split(":", 2) : ["slack", addr];
    const result = await setInboxBinding("default", platform, id);
    if (!result.ok) {
      setError(result.error || t("inbox.cfgUpdateFailed"));
      return;
    }
    setError(null);
    setDraft("");
    load();
  };
  const clear = async () => {
    const result = await setInboxBinding("default", null, "");
    if (!result.ok) {
      setError(result.error || t("inbox.cfgClearFailed"));
      return;
    }
    setError(null);
    load();
  };

  const draftAddr = draft.trim();
  const [draftPlatform, draftTarget] = draftAddr.includes(":")
    ? draftAddr.split(":", 2)
    : ["slack", draftAddr];
  const slack = connectors.find((c) => c.name === "slack");
  const teamId =
    draftPlatform === "slack" && draftTarget.includes("/")
      ? draftTarget.split("/", 1)[0]
      : null;
  const owners =
    draftPlatform !== "slack"
      ? []
      : teamId
        ? slack?.workspaces?.find((w) => w.team_id === teamId)?.approval_owner_ids ?? []
        : slack?.approval_owner_ids ?? [];
  const slackOwnerUnknown = draftPlatform === "slack" &&
    (connectorsRead.data === undefined || connectorsRead.failed || connectorsRead.loading);
  const missingSlackOwner = !slackOwnerUnknown &&
    draftPlatform === "slack" && draftTarget.length > 0 && owners.length === 0;

  // Show the channel's NAME when the recent list knows it (raw address as the fallback/tooltip).
  const known = recent.find((c) => c.channel === target)?.name;

  return (
    <div className={CARD + " p-4"} data-testid="inbox-mirror-card">
      <div className="font-semibold text-body mb-1">{t("inbox.cfgUnattended")}</div>
      <InboxReadNotice reads={[recentRead, connectorsRead, routingRead]} onRetry={load} testId="inbox-mirror-read" />
      {routingRead.data !== undefined && <p className="text-caption text-muted mb-3">
        {t("inbox.cfgMirrorPre")}
        <strong className="text-ink font-medium" title={target || undefined}>
          {known ? `#${known}` : target || t("inbox.cfgInAppOnly")}
        </strong>
        {t("inbox.cfgMirrorPost")}
      </p>}
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-muted shrink-0">
          <Icon name="plug" size={16} />
        </span>
        <ChannelPicker value={draft} onChange={setDraft} recent={recent} onSubmit={save} />
        <button
          className={BTN_ACCENT_SM}
          disabled={!draft.trim() || slackOwnerUnknown || missingSlackOwner}
          onClick={save}
        >
          {t("inbox.cfgSet")}
        </button>
        {target && (
          <button className="text-caption text-danger/80 hover:text-danger" onClick={clear}>
            {t("inbox.cfgClear")}
          </button>
        )}
      </div>
      {missingSlackOwner && (
        <p className="text-caption text-warnInk mt-2">
          {t("inbox.cfgOwnerWarn")}
        </p>
      )}
      {error && <p className="text-caption text-warnInk mt-2">{error}</p>}
    </div>
  );
}

// Which session handles incoming DMs to the bot. None → DMs park in the Unrouted section below.
function DmRouteCard() {
  const { t } = useTranslation();
  const sessionsRead = useInboxRead(getSessions);
  const dmRead = useInboxRead(getDmRoute);
  const dm = dmRead.data ?? "";

  const load = () => {
    void sessionsRead.reload();
    void dmRead.reload();
  };

  const real = (sessionsRead.data ?? []).filter((s) => !s.session_id.startsWith("__"));
  const choose = async (sessionId: string) => {
    await setDmRoute(sessionId);
    load();
  };

  return (
    <div className={CARD + " p-4"} data-testid="inbox-dm-card">
      <div className="font-semibold text-body mb-1">{t("inbox.cfgDm")}</div>
      <p className="text-caption text-muted mb-3">
        {t("inbox.cfgDmSub")}
      </p>
      <InboxReadNotice reads={[sessionsRead, dmRead]} onRetry={load} testId="inbox-dm-read" />
      {dmRead.data !== undefined && <div className="flex items-center gap-2">
        <span className="text-muted shrink-0">
          <Icon name="chat" size={16} />
        </span>
        <select aria-label={t("inbox.cfgDm")} className={"flex-1 " + SELECT} value={dm} onChange={(e) => choose(e.target.value)}>
          <option value="">{t("inbox.cfgDmNone")}</option>
          {dm && !real.some(session => session.session_id === dm) && <option value={dm}>{dm}</option>}
          {real.map((s) => (
            <option key={s.session_id} value={s.session_id}>
              {s.title || s.session_id}
            </option>
          ))}
        </select>
      </div>}
    </div>
  );
}

// Which sessions listen to which channels (inbound), and where each routes its Inbox (outbound).
// Subscriptions can be created by the agent (it asks you via ask_user) or added here directly.
function SubscriptionsCard() {
  const { t } = useTranslation();
  const subsRead = useInboxRead(getSubscriptions);
  const sessionsRead = useInboxRead(getSessions);
  const recentRead = useInboxRead(getRecentChannels);
  const subs = subsRead.data;
  const recent = recentRead.data ?? [];
  const [addSession, setAddSession] = useState("");
  const [addChannel, setAddChannel] = useState("");

  const load = () => {
    void subsRead.reload();
    void sessionsRead.reload();
    void recentRead.reload();
  };

  const real = (sessionsRead.data ?? []).filter((s) => !s.session_id.startsWith("__"));
  const add = async () => {
    if (!addSession || !addChannel.trim()) return;
    await subscribeChannel(addSession, addChannel.trim());
    setAddChannel("");
    load();
  };
  const remove = async (sessionId: string, channel: string) => {
    await unsubscribeChannel(sessionId, channel);
    load();
  };

  return (
    <div className={CARD + " mb-4 overflow-x-auto"} data-testid="inbox-subscriptions-card">
      <div className="px-4 py-3 border-b border-line flex items-center gap-2">
        <span className="text-muted shrink-0">
          <Icon name="plug" size={15} />
        </span>
        <span className="font-semibold text-body">{t("inbox.cfgSubs")}</span>
        <span className="text-caption text-muted">{t("inbox.cfgSubsSub")}</span>
      </div>
      <div className="px-4">
        <InboxReadNotice reads={[subsRead, sessionsRead, recentRead]} onRetry={load} testId="inbox-subscriptions-read" />
      </div>

      {subs && subs.length > 0 ? (
        <table className="w-full min-w-[680px] text-body" data-testid="inbox-subscriptions-table">
          <thead className="text-caption uppercase tracking-[0.04em] text-faint whitespace-nowrap">
            <tr className="text-left">
              <th className="font-medium px-4 py-2">{t("inbox.cfgColSession")}</th>
              <th className="font-medium px-4 py-2">{t("inbox.cfgColListens")}</th>
              <th className="font-medium px-4 py-2">{t("inbox.cfgColRoutes")}</th>
              <th className="px-4 py-2" />
            </tr>
          </thead>
          <tbody>
            {subs.map((s, i) => (
              <tr className="border-t border-line" key={i}>
                <td className="px-4 py-2.5 truncate max-w-[12rem]" title={s.session_title}>
                  {s.session_title}
                </td>
                <td className="px-4 py-2.5">
                  <span className="inline-flex items-center gap-1.5" title={s.channel}>
                    <span className="text-muted shrink-0">
                      <Icon name="plug" size={13} />
                    </span>
                    {s.channel_name ? `#${s.channel_name}` : s.channel}
                    {s.channel_name && (
                      <span className="text-caption text-faint">{s.channel}</span>
                    )}
                  </span>
                  {s.collision && (
                    <span
                      className="ml-1.5 text-caption text-warnInk bg-warnSoft/70 border border-warnInk/15 rounded px-1.5 py-0.5"
                      title={t("inbox.cfgCollisionTitle")}
                    >
                      {t("inbox.cfgCollision")}
                    </span>
                  )}
                </td>
                <td className="px-4 py-2.5 text-muted">{s.routing_target || "—"}</td>
                <td className="px-4 py-2.5 text-right">
                  <button
                    className="text-faint hover:text-danger"
                    title={t("inbox.cfgUnsubscribe")}
                    onClick={() => remove(s.session_id, s.channel)}
                  >
                    ×
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : subs !== undefined ? (
        <div className="px-4 py-3 text-caption text-muted">
          {t("inbox.cfgSubsEmpty")}
        </div>
      ) : null}

      <div className="border-t border-line px-4 py-3 flex items-center gap-2 flex-wrap" data-testid="inbox-subscription-form">
        <select
          aria-label={t("inbox.cfgChooseSession")}
          className={SELECT}
          value={addSession}
          onChange={(e) => setAddSession(e.target.value)}
        >
          <option value="">{t("inbox.cfgChooseSession")}</option>
          {real.map((s) => (
            <option key={s.session_id} value={s.session_id}>
              {s.title || s.session_id}
            </option>
          ))}
        </select>
        <ChannelPicker value={addChannel} onChange={setAddChannel} recent={recent} onSubmit={add} />
        <button className={BTN_ACCENT_SM} disabled={!addSession || !addChannel.trim()} onClick={add}>
          {t("inbox.cfgSubscribe")}
        </button>
      </div>
    </div>
  );
}

// Dead-letter view: inbound messages that had no destination (e.g. a DM with no session designated)
// and background turns that failed (e.g. a dead model). Read-only — for visibility/debugging.
function UnroutedTable() {
  const { t } = useTranslation();
  const itemsRead = useInboxRead(getUnrouted);
  const items = itemsRead.data;

  return (
    <div className={CARD + " overflow-x-auto"}>
      {(itemsRead.loading || itemsRead.failed || items?.length === 0) && <div className="p-4">
        <InboxReadNotice reads={[itemsRead]} onRetry={itemsRead.reload} testId="inbox-unrouted-read" />
        {items?.length === 0 && <p className="text-body text-muted">{t("inbox.cfgUnroutedEmpty")}</p>}
      </div>}
      {items !== undefined && items.length > 0 && <table className="w-full text-body">
        <thead className="text-caption uppercase tracking-[0.04em] text-faint">
          <tr className="text-left">
            <th className="font-medium px-4 py-2">{t("inbox.cfgColWhen")}</th>
            <th className="font-medium px-4 py-2">{t("inbox.cfgColSource")}</th>
            <th className="font-medium px-4 py-2">{t("inbox.cfgColReason")}</th>
            <th className="font-medium px-4 py-2">{t("inbox.cfgColMessage")}</th>
          </tr>
        </thead>
        <tbody>
          {(items ?? []).map((it, i) => (
            <tr className="border-t border-line" key={i}>
              <td className="px-4 py-2.5 text-muted whitespace-nowrap">
                {new Date(it.ts * 1000).toLocaleString()}
              </td>
              <td className="px-4 py-2.5" title={it.sender}>
                {it.source}
              </td>
              <td className="px-4 py-2.5">
                <span className="text-warnInk" title={it.reason}>
                  {it.reason}
                </span>
              </td>
              <td className="px-4 py-2.5 text-muted truncate max-w-[16rem]" title={it.text}>
                {it.text}
              </td>
            </tr>
          ))}
        </tbody>
      </table>}
    </div>
  );
}
