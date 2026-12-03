import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  addSlackApprovalOwner,
  allowUser,
  disallowUser,
  disconnectSlackWorkspace,
  getSlackDirectory,
  getSubscriptions,
  resolveUnauthorized,
  removeSlackApprovalOwner,
  unsubscribeChannel,
  type Connector,
  type ParkedMessage,
  type SlackMember,
  type SlackStatus,
  type SlackWorkspace,
  type Subscription,
} from "../../api";
import { ConnectorBadge } from "../../connectors/ConnectorIcon";
import { AddConnectionModal } from "./AddConnectionModal";
import type { DetailProps } from "./ConnectorsSection";
import { SlackHowItWorks } from "./SlackHowItWorks";
import { ToolsDisclosure } from "./ToolsDisclosure";
import { FOOT, GRP, GRP_H, PILL_ACCENT, PILL_LINE, ROW, TAG_WARN, XBTN } from "./ui";

// The Slack detail page (UX-DECISIONS §21): one group per connected workspace —
// People (allow-list) · Waiting (parked senders) · Listening (session ↔ channel) ·
// Disconnect — because Slack ids are workspace-scoped, everything is filed under
// the workspace it belongs to. Adding a workspace goes through the ONE entry
// point: the header button → AddConnectionModal (One click | Manual).

/** Two-letter initials for a person chip. */
function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

const LABEL = "text-[12.5px] text-muted w-24 shrink-0";

/** The relay status line, one honest layer at a time: sign-in → socket → live.
 * Dot color + text; never a synthetic "Slack is down" claim. */
function relayHealth(
  t: (k: string) => string,
  slack: SlackStatus | null,
): { dot: string; text: string } {
  if (!slack) return { dot: "bg-ok", text: t("connDetail.relayLive") };
  if (!slack.signed_in)
    return { dot: "bg-warnInk", text: t("connDetail.relaySignInNeeded") };
  if (slack.relay.state === "offline")
    return { dot: "bg-faint/60", text: t("connDetail.relayOffline") };
  if (slack.relay.state === "reconnecting")
    return { dot: "bg-warnInk", text: t("connDetail.relayReconnecting") };
  return { dot: "bg-ok", text: t("connDetail.relayLive") };
}

export function SlackDetail({ c, cloud, slack, onChanged }: DetailProps) {
  const { t } = useTranslation();
  const [adding, setAdding] = useState(false);
  const [subs, setSubs] = useState<Subscription[]>([]);
  const loadSubs = () => getSubscriptions().then(setSubs).catch(() => setSubs([]));
  useEffect(() => {
    loadSubs();
  }, [c.name]);

  const relay = c.mode === "relay";
  const workspaces = c.workspaces ?? [];
  const changed = () => {
    onChanged();
    loadSubs();
  };

  return (
    <div data-testid="slack-workspaces">
      <div className="flex items-center gap-3.5 mb-5">
        <ConnectorBadge connector={c} size={44} title="Slack" />
        <div className="min-w-0 flex-1">
          <h2 className="text-[20px] font-semibold tracking-tight leading-tight">Slack</h2>
          <div className="text-[12.5px] text-muted flex items-center gap-1.5">
            {c.connected ? (
              <>
                <span
                  className={
                    "w-2 h-2 rounded-full " + (relay ? relayHealth(t, slack).dot : "bg-ok")
                  }
                />
                <span data-testid="slack-mode-badge">
                  {relay
                    ? relayHealth(t, slack).text
                    : t("connDetail.slackSocketMode")}
                </span>
              </>
            ) : (
              <span>{t("connDetail.notConnected")}</span>
            )}
          </div>
        </div>
        {relay || !c.connected ? (
          <button className={PILL_ACCENT} data-testid="add-workspace-btn" onClick={event => {event.currentTarget.focus({preventScroll:true});setAdding(true);}}>
            {t("connDetail.addWorkspace")}
          </button>
        ) : null}
      </div>

      {!c.connected && (
        <div className={GRP}>
          <div className={ROW + " text-[12.5px] text-muted"} data-testid="slack-not-connected-note">
            {cloud === null ? (
              t("connDetail.slackNotConnLocal")
            ) : (
              <>
                {t("connDetail.slackNotConnDesc")}
                {cloud.signed_in ? "" : t("connDetail.slackNotConnCloud")}
              </>
            )}
          </div>
        </div>
      )}

      {/* UX-027: post-connect orientation — status line + animated how-it-works
          carousel (collapsible; collapsed state is the local "seen" flag). */}
      {relay && workspaces.length > 0 && <SlackHowItWorks workspaces={workspaces} />}

      {relay &&
        workspaces.map((w) => (
          <WorkspaceGroup
            key={w.team_id}
            c={c}
            w={w}
            subs={subs}
            tokenOk={slack?.teams?.[w.team_id]?.token_ok !== false}
            onChanged={changed}
          />
        ))}

      {/* Manual Socket Mode: one workspace, the flat allow-list (unchanged semantics). */}
      {c.connected && !relay && (
        <div data-testid="slack-manual-card">
          <div className={GRP_H}>{c.account || t("connDetail.workspaceFallback")} <span className="font-normal text-faint">{t("connDetail.manualTokensTag")}</span></div>
          <div className={GRP}>
            <PeopleRow
              allowed={c.allowed_users}
              names={c.allowed_user_names}
              protectedIds={c.approval_owner_ids}
              teamId={null}
              onRemove={(u) => disallowUser("slack", u).then(changed)}
              onChanged={changed}
            />
            <ApprovalOwnersRow
              owners={c.approval_owner_ids ?? []}
              names={c.approval_owner_names}
              editable
              onChanged={changed}
            />
            {(c.unauthorized ?? [])
              .filter((m) => !m.team_id)
              .map((m) => (
                <WaitingRow key={m.id} m={m} onChanged={changed} />
              ))}
            <ListeningRows
              subs={subs.filter((s) => s.channel.startsWith("slack:") && !s.channel.includes("/"))}
              onChanged={changed}
            />
          </div>
        </div>
      )}

      <ToolsDisclosure c={c} onChanged={onChanged} />
      {c.connected && (
        <div className={FOOT + " mt-2"}>{t("connDetail.slackNamesFoot")}</div>
      )}

      {adding && (
        <AddConnectionModal
          c={c}
          cloud={cloud}
          title={t("connDetail.addWorkspaceTitle")}
          onClose={() => setAdding(false)}
          onChanged={changed}
        />
      )}
    </div>
  );
}

function WorkspaceGroup({
  c,
  w,
  subs,
  tokenOk,
  onChanged,
}: {
  c: Connector;
  w: SlackWorkspace;
  subs: Subscription[];
  tokenOk: boolean;
  onChanged: () => void;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const parked = (c.unauthorized ?? []).filter((m) => m.team_id === w.team_id);
  const listening = subs.filter((s) => s.channel.startsWith(`slack:${w.team_id}/`));
  const empty = w.allowed_users.length === 0 && parked.length === 0 && listening.length === 0;

  const disconnect = async () => {
    setBusy(true);
    await disconnectSlackWorkspace(w.team_id);
    setBusy(false);
    onChanged();
  };

  return (
    <div data-testid={`slack-workspace-${w.team_id}`}>
      <div className={GRP_H + " flex items-center gap-2"}>
        <span>
          {/* Domain beats raw id as the differentiator (names can collide across
              workspaces; domains can't). The id stays reachable on hover. */}
          {w.account || w.team_id}{" "}
          <span className="font-normal text-faint" title={w.team_id}>
            · {w.domain || w.team_id}
          </span>
        </span>
        {!tokenOk && (
          <span className={TAG_WARN} data-testid={`token-warn-${w.team_id}`}>
            {t("connDetail.tokenRevoked")}
          </span>
        )}
      </div>
      <div className={GRP}>
        {empty ? (
          <>
            <div className={ROW}>
              <span className="min-w-0 flex-1 text-[12.5px] text-muted flex items-center gap-2 flex-wrap">
                <span>{t("connDetail.slackEmptyAllowed")}</span>
                <PersonPicker teamId={w.team_id} allowed={[]} onChanged={onChanged} />
              </span>
              <DisconnectBtn teamId={w.team_id} busy={busy} onClick={disconnect} />
            </div>
            <ApprovalOwnersRow
              owners={w.approval_owner_ids ?? []}
              names={w.approval_owner_names}
              installerId={w.installer_user_id}
              installerName={w.installer_name}
              editable={false}
              onChanged={onChanged}
            />
          </>
        ) : (
          <>
            <PeopleRow
              allowed={w.allowed_users}
              names={w.allowed_user_names}
              protectedIds={w.approval_owner_ids}
              teamId={w.team_id}
              installerId={w.installer_user_id}
              installerName={w.installer_name}
              onRemove={(u) => disallowUser("slack", u, w.team_id).then(onChanged)}
              onChanged={onChanged}
            />
            <ApprovalOwnersRow
              owners={w.approval_owner_ids ?? []}
              names={w.approval_owner_names}
              installerId={w.installer_user_id}
              installerName={w.installer_name}
              editable={false}
              onChanged={onChanged}
            />
            {parked.map((m) => (
              <WaitingRow key={m.id} m={m} onChanged={onChanged} />
            ))}
            <ListeningRows subs={listening} onChanged={onChanged} />
            <div className={ROW}>
              <span className="flex-1" />
              <DisconnectBtn teamId={w.team_id} busy={busy} onClick={disconnect} />
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function DisconnectBtn({ teamId, busy, onClick }: { teamId: string; busy: boolean; onClick: () => void }) {
  const { t } = useTranslation();
  return (
    <button
      className="text-[12.5px] text-danger/80 hover:text-danger shrink-0"
      data-testid={`disconnect-workspace-${teamId}`}
      title={t("connDetail.disconnectWsTitle")}
      onClick={onClick}
      disabled={busy}
    >
      {busy ? t("connDetail.disconnecting") : t("connDetail.disconnectWs")}
    </button>
  );
}

function PeopleRow({
  allowed,
  names,
  protectedIds,
  teamId,
  installerId,
  installerName,
  onRemove,
  onChanged,
}: {
  allowed: string[];
  names?: Record<string, string | null>;
  protectedIds?: string[];
  teamId: string | null; // null = manual flat list (directory queries as "default")
  installerId?: string; // authed_user — pre-added on managed connect (UX-027)
  installerName?: string;
  onRemove: (userId: string) => void;
  onChanged: () => void;
}) {
  const { t } = useTranslation();
  // The installer's chip reads "you" — their name may still be unresolved (it's
  // fetched lazily for outbound attribution), so fall back to a literal "You".
  const label = (u: string) =>
    names?.[u] || (u === installerId ? installerName || t("hiw.youFallback") : u);
  return (
    <div className={ROW}>
      <span className={LABEL}>{t("connDetail.peopleLabel")}</span>
      <span className="min-w-0 flex-1 flex flex-wrap items-center gap-1.5">
        {allowed.length === 0 && (
          <span className="text-[12px] text-faint">{t("connDetail.nobodyPick")}</span>
        )}
        {allowed.map((u) => (
          <span
            key={u}
            className="inline-flex items-center gap-1.5 pl-1 pr-2 py-0.5 rounded-full bg-paper border border-line text-[12.5px]"
            title={`id ${u}`}
            data-testid={u === installerId ? "people-chip-you" : undefined}
          >
            <span className="w-5 h-5 rounded-full bg-accentSoft text-accent grid place-items-center text-micro font-bold">
              {initials(label(u))}
            </span>
            {label(u)}
            {u === installerId && <span className="text-micro text-faint">{t("connDetail.youTag")}</span>}
            {protectedIds?.includes(u) ? (
              <span
                className="text-micro text-faint"
                title={t("connDetail.removeOwnerFirst")}
              >
                {t("connDetail.ownerTag")}
              </span>
            ) : (
              <button className={XBTN} title={t("common.remove")} onClick={() => onRemove(u)}>
                ×
              </button>
            )}
          </span>
        ))}
        <PersonPicker teamId={teamId} allowed={allowed} onChanged={onChanged} />
      </span>
    </div>
  );
}

// "Find your name in a list": typeahead over the workspace directory (users.list,
// cached on the desktop). A pick lands on the allow-list with the display name in
// hand — the park→approve flow stays as the path for senders nobody pre-added.
function PersonPicker({
  teamId,
  allowed,
  onChanged,
  onPick,
  buttonLabel,
  testId,
}: {
  teamId: string | null;
  allowed: string[];
  onChanged: () => void;
  onPick?: (member: SlackMember) => Promise<{ ok: boolean; error?: string }>;
  buttonLabel?: string;
  testId?: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [rows, setRows] = useState<SlackMember[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const wrap = useRef<HTMLSpanElement | null>(null);
  const btn = useRef<HTMLButtonElement | null>(null);
  const panel = useRef<HTMLDivElement | null>(null);
  const closeAndFocus = () => { setOpen(false); btn.current?.focus(); };
  // Fixed-position drop: the group cards clip overflow (GRP is overflow-hidden),
  // so an absolute popover inside them would be cut off after the first row.
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);
  const toggle = () => {
    if (open) return setOpen(false);
    const r = btn.current?.getBoundingClientRect();
    setPos(r ? { top: r.bottom + 4, left: Math.min(r.left, window.innerWidth - 300) } : null);
    setOpen(true);
  };
  // A fixed drop doesn't move the page, so when the button sits low in the window the
  // panel would open past the bottom edge and its rows become unreachable. Once rendered,
  // measure it and flip it above the button when it doesn't fit below.
  useEffect(() => {
    if (!open) return;
    const el = panel.current;
    const btnRect = btn.current?.getBoundingClientRect();
    if (!el || !btnRect) return;
    const below = btnRect.bottom + 4;
    const above = btnRect.top - el.offsetHeight - 4;
    const fitsBelow = below + el.offsetHeight <= window.innerHeight;
    const fitsAbove = above >= 4;
    if (!fitsBelow && fitsAbove) setPos((p) => (p ? { ...p, top: above } : p));
  }, [open, rows, q]);

  useEffect(() => {
    if (!open) return;
    const timer = setTimeout(() => {
      getSlackDirectory(teamId || "default", q)
        .then((r) => {
          if (r.ok) {
            setRows(r.members || []);
            setErr(null);
          } else setErr(r.error || t("connDetail.directoryUnavailable"));
        })
        .catch(() => setErr(t("connDetail.directoryUnavailable")));
    }, 200);
    return () => clearTimeout(timer);
  }, [open, q, teamId]);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [open]);

  const pick = async (m: SlackMember) => {
    const result = onPick
      ? await onPick(m)
      : await allowUser("slack", m.id, teamId, m.name);
    if (result?.ok === false) {
      setErr(result.error || t("connDetail.couldNotAddPerson"));
      return;
    }
    closeAndFocus();
    setQ("");
    onChanged();
  };
  const candidates = rows.filter((m) => !allowed.includes(m.id));

  return (
    <span className="relative" ref={wrap}>
      <button
        ref={btn}
        className="inline-flex items-center px-2 py-0.5 rounded-full border border-dashed border-line text-[12.5px] text-muted hover:text-ink hover:border-faint"
        data-testid={testId || `add-person-${teamId || "default"}`}
        title={t("connDetail.pickerTitle")}
        onClick={toggle}
      >
        {buttonLabel || t("connDetail.addPerson")}
      </button>
      {open && (
        <div
          className="fixed z-50 w-72 rounded-xl border border-line bg-panel shadow-lg p-1"
          style={{ top: pos?.top, left: pos?.left }}
          data-testid="person-picker"
          ref={panel}
          onKeyDown={(e) => {
            if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeAndFocus(); }
          }}
        >
          <input
            autoFocus
            className="w-full bg-paper border border-line rounded-lg px-2 py-1 text-[12.5px] outline-none placeholder:text-faint"
            placeholder={t("connDetail.typeaheadPlaceholder")}
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
          <div className="max-h-56 overflow-y-auto py-1">
            {err ? (
              <div className="px-2 py-1.5 text-[12px] text-warnInk">{err}</div>
            ) : candidates.length === 0 ? (
              <div className="px-2 py-1.5 text-[12px] text-faint">{t("connDetail.noMatches")}</div>
            ) : (
              candidates.map((m) => (
                <button
                  key={m.id}
                  className="block w-full text-left px-2 py-1.5 rounded-lg hover:bg-paper"
                  data-testid={`pick-person-${m.id}`}
                  title={`id ${m.id}`}
                  onMouseDown={(e) => {
                    // Keep the search focus during a pointer click; native click also
                    // covers Enter/Space and assistive-technology activation.
                    e.preventDefault();
                  }}
                  onClick={() => { void pick(m); }}
                >
                  <span className="text-[12.5px] font-medium">{m.name}</span>{" "}
                  <span className="text-caption text-faint">@{m.handle}</span>
                  {m.guest && (
                    <span className="ml-1.5 text-micro text-warnInk bg-warnSoft/70 border border-warnInk/15 rounded px-1 py-0.5">
                      {t("connDetail.guest")}
                    </span>
                  )}
                </button>
              ))
            )}
          </div>
          <div className="px-2 pb-1 text-micro text-faint">
            {t("connDetail.pickerFoot")}
          </div>
        </div>
      )}
    </span>
  );
}

function ApprovalOwnersRow({
  owners,
  names,
  installerId,
  installerName,
  editable,
  onChanged,
}: {
  owners: string[];
  names?: Record<string, string | null>;
  installerId?: string;
  installerName?: string;
  editable: boolean;
  onChanged: () => void;
}) {
  const { t } = useTranslation();
  const [err, setErr] = useState<string | null>(null);
  const label = (u: string) =>
    names?.[u] || (u === installerId ? installerName || t("hiw.youFallback") : u);
  const remove = async (userId: string) => {
    const result = await removeSlackApprovalOwner(userId);
    if (!result.ok) {
      setErr(result.error || t("connDetail.couldNotRemoveOwner"));
      return;
    }
    setErr(null);
    onChanged();
  };
  return (
    <div className={ROW} data-testid="slack-approval-owners">
      <span className={LABEL}>{t("connDetail.approvalsLabel")}</span>
      <span className="min-w-0 flex-1 flex flex-wrap items-center gap-1.5">
        {owners.length === 0 && (
          <span className="text-[12px] text-warnInk">
            {t("connDetail.ownerEmpty")}
          </span>
        )}
        {owners.map((u) => (
          <span
            key={u}
            className="inline-flex items-center gap-1.5 pl-1 pr-2 py-0.5 rounded-full bg-paper border border-line text-[12.5px]"
            title={`id ${u}`}
            data-testid={`approval-owner-${u}`}
          >
            <span className="w-5 h-5 rounded-full bg-accentSoft text-accent grid place-items-center text-micro font-bold">
              {initials(label(u))}
            </span>
            {label(u)}
            {u === installerId && <span className="text-micro text-faint">{t("connDetail.installerTag")}</span>}
            {editable && (
              <button className={XBTN} title={t("connDetail.couldNotRemoveOwner")} onClick={() => remove(u)}>
                ×
              </button>
            )}
          </span>
        ))}
        {editable && (
          <PersonPicker
            teamId={null}
            allowed={owners}
            onChanged={onChanged}
            onPick={(m) => addSlackApprovalOwner(m.id, m.name)}
            buttonLabel={t("connDetail.addOwner")}
            testId="add-approval-owner"
          />
        )}
        {!editable && owners.length > 0 && (
          <span className="text-caption text-faint">{t("connDetail.setByInstaller")}</span>
        )}
        {err && <span className="basis-full text-caption text-warnInk">{err}</span>}
      </span>
    </div>
  );
}

function WaitingRow({ m, onChanged }: { m: ParkedMessage; onChanged: () => void }) {
  const { t } = useTranslation();
  const act = async (action: "dismiss" | "allow" | "allow_deliver") => {
    await resolveUnauthorized("slack", m.id, action);
    onChanged();
  };
  return (
    <div className={ROW + " bg-warnSoft/25"} data-testid={`waiting-${m.id}`}>
      <span className={LABEL}>{t("connDetail.waitingLabel")}</span>
      <span className="min-w-0 flex-1">
        <span className="font-medium text-[13px]">{m.user_name || m.user_id}</span>{" "}
        <span className="text-[12.5px] text-muted">{t("conn.parkedIn", { chat: m.chat_name || m.chat_id })}</span>
        <span className="block text-[12.5px] text-muted truncate">“{m.text}”</span>
      </span>
      <button
        className={PILL_ACCENT + " !py-1"}
        data-testid={`parked-allow-deliver-${m.id}`}
        title={t("connDetail.allowDeliverMsgTitle")}
        onClick={() => act("allow_deliver")}
      >
        {t("slack.allowDeliver")}
      </button>
      <button
        className={PILL_LINE + " !py-1"}
        data-testid={`parked-allow-${m.id}`}
        title={t("connDetail.allowMsgTitle")}
        onClick={() => act("allow")}
      >
        {t("conn.allowBtn")}
      </button>
      <button className={XBTN + " px-1"} data-testid={`parked-dismiss-${m.id}`} title={t("common.dismiss")} onClick={() => act("dismiss")}>
        ×
      </button>
    </div>
  );
}

function ListeningRows({ subs, onChanged }: { subs: Subscription[]; onChanged: () => void }) {
  const { t } = useTranslation();
  if (subs.length === 0) return null;
  return (
    <div className={ROW} data-testid="listening-slack">
      <span className={LABEL}>{t("connDetail.listeningLabel")}</span>
      <span className="min-w-0 flex-1 space-y-1">
        {subs.map((s) => (
          <span key={s.session_id + s.channel} className="flex items-center gap-2 text-[12.5px]">
            <span className="font-medium truncate" title={s.session_id}>
              {s.session_title || s.session_id}
            </span>
            <span className="text-faint">←</span>
            <span className="text-muted truncate" title={s.channel}>
              {s.channel_name ? `#${s.channel_name}` : s.channel}
            </span>
            <button
              className={XBTN + " ml-auto"}
              title={t("connDetail.unsubscribeTitle")}
              onClick={async () => {
                await unsubscribeChannel(s.session_id, s.channel);
                onChanged();
              }}
            >
              ×
            </button>
          </span>
        ))}
      </span>
    </div>
  );
}
