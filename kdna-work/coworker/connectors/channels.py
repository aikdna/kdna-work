"""The channel surface — ONE source of truth for "which channels can talk, and are they alive".

渠道面 2026-09-20 (design: `docs/integration/channel-surface-design-20260920.md`, Owner ask:
"确保用户能快速配置、一定不能复杂").

Both surfaces — the desktop Settings ▸ 渠道 page and ``kdna-work-home channels …`` — read this
module. The list of channels, their fields, their instructions, their validation and their error
copy all come from :mod:`coworker.connectors.descriptors`; nothing here re-declares a field name
or a per-channel rule, so the two surfaces cannot drift apart.

The one thing this module owns is the *presentation contract* the two surfaces share:

* :func:`channel_catalog` / :func:`channel_row` — the list (channels the product can really talk
  through, plus the honest "⌀ not supported" rows for the names users will look for);
* :func:`probe` — a real API call that returns the identity, or a NAMED failure (never a fake
  green light);
* :func:`test_message` — a real outbound message through the existing ``send_message`` sender;
* :func:`add` / :func:`remove` — the same connect/disconnect the Connectors page uses.

A channel is a channel only when its descriptor says ``channels=True`` *and* ``two_way=True``;
``two_way=False`` connectors (email, Discord, WhatsApp, Gmail…) never render here, because an
entry that looks like a chat but can only send is exactly the "complex + dishonest" the design
set out to remove.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Optional

from ..secrets import SecretStore
from .adapters import telegram_inbound_available, telegram_inbound_status
from .descriptors import ConnectorDescriptor, get_descriptor, list_descriptors
from .setup import connect_connector, connector_list, disconnect_connector

#: Transport metadata per two-way channel (shared contract with desktop Channels UI).
CHANNEL_TRANSPORTS: dict[str, dict[str, Any]] = {
    "feishu": {"transport_mode": "websocket", "requires_public_ip": False},
    "telegram": {"transport_mode": "long_polling", "requires_public_ip": False},
    "slack": {"transport_mode": "socket_mode", "requires_public_ip": False},
}

DEFAULT_DM_POLICY = "pairing"
DEFAULT_SOUL_POLICY = "local_soul"
DEFAULT_ALLOW_SOUL_EXTRACTION = False

#: The "send a test message" default text. The GUI passes its own translated line through the
#: SAME sender; the CLI has no locale and uses this.
DEFAULT_TEST_TEXT = (
    "kdna work test message — reply here and the desktop will pick it up."
)
OUTBOUND_TEST_TEXT = "This is a test message from KDNA Work."

#: Where the surface remembers the last REAL probe per channel (identity + outcome), so the
#: status light reflects a check that actually happened instead of "a token exists somewhere".
_PROBE_KEY = "channels:probe"

#: Named probe failures. One copy for both surfaces — the GUI localizes by CODE and falls back
#: to this text, the CLI prints it verbatim.
#:
#: 渠道面 2026-09-20 第二单: every sentence here has to move the user to the NEXT step, and the
#: provider's own prose ("Not Found") never becomes the headline — it stays in `detail`, which is
#: labelled as the raw service line for support. `{where}` is filled with the channel's own
#: credential page (the descriptor's `setup_url`) and `{status}` with the HTTP status the service
#: answered with, so the fallback still says what actually happened.
REASONS: dict[str, str] = {
    "not_a_channel": "this connector is not a two-way channel",
    "not_connected": "nothing is connected for this channel yet",
    "invalid_token": (
        "the service rejected the token — it is wrong or has been revoked. Copy a fresh one at "
        "{where} and paste that instead"
    ),
    "missing_permission": (
        "the token is valid but the bot lacks a permission this channel needs (or was removed "
        "from the chat) — re-check the scopes the service asks for, or invite the bot again"
    ),
    "unreachable": (
        "the service could not be reached (network, DNS, timeout or a proxy) — check this "
        "computer's connection, then try again"
    ),
    "bad_response": (
        "something answered, but not with the service's own response (a proxy, a captive "
        "network or a wrong API address does this) — check the network or proxy settings, then "
        "try again"
    ),
    # The last resort: name the status we DID get, and say plainly that nothing readable came with
    # it. "unknown" may never be the first answer for a shape we can recognize.
    "unknown": (
        "the service answered HTTP {status} with no readable reason — try again; if it keeps "
        "failing, check the service's status"
    ),
    "no_contact": (
        "nobody has messaged this channel yet, so there is no conversation to send into — "
        "open the channel, message the bot once, then try again"
    ),
    "no_outbound_contact": "There is no saved Telegram conversation to send a test message to.",
    "inbound_unavailable": "This build can send Telegram messages. Receiving requires a build with Telegram support.",
    "inbound_not_listening": "The Telegram listener is stopped. Saved settings are still available.",
    "send_failed": (
        "the service refused the send without a readable reason — check that the bot is still in "
        "the chat, then try again"
    ),
    "not_supported": "not supported yet",
    "one_way": "this connector can only send, it cannot receive a reply",
    "missing_fields": (
        "a required field is empty — fill it in and connect again"
    ),
}

#: The `unknown` sentence when the service never produced an HTTP status at all (the request died
#: on the way). Separate text rather than a hole in the sentence.
UNKNOWN_WITHOUT_STATUS = "the check failed without an HTTP answer from the service — try again"

#: What `{where}` falls back to when a channel has no credential page of its own.
_WHERE_FALLBACK = "the page you created the token on"

#: Names users will look for on a channel page. Every row here is honest about WHY it is not
#: offered, and none of them gets a button (design §3.1: no fake doors). When a descriptor
#: exists, the reason is derived from it instead of being restated here.
_UNSUPPORTED_LOOKUPS: tuple[tuple[str, str], ...] = (
    ("feishu", "飞书 / Lark"),
    ("wecom", "企业微信"),
    ("email", "邮件"),
    ("discord", "Discord"),
    ("whatsapp", "WhatsApp"),
)

#: Token shapes that must never survive into an error string. Telegram puts the token in the
#: request PATH (`/bot<token>/getMe`), so an exception message that quotes a URL would print it.
_SECRET_SHAPES = (
    re.compile(r"bot\d{6,}:[A-Za-z0-9_\-]{10,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{5,}"),
    re.compile(r"\b[tu]-[A-Za-z0-9._\-]{12,}"),
)

_SECRET_KV_SHAPES = (
    re.compile(
        r'(?i)((?:app_secret|AppSecret|tenant_access_token)["\']?\s*[:=]\s*["\']?)([^"\'\s,&}]+)'
    ),
)


# --------------------------------------------------------------------------- #
# the catalog
# --------------------------------------------------------------------------- #
def channel_descriptors() -> list[ConnectorDescriptor]:
    """The descriptors this surface is generated from: two-way chat channels only."""
    return [
        d
        for d in list_descriptors()
        if d.channels and d.two_way and not d.experimental and d.available
    ]


def channel_names() -> list[str]:
    return [d.name for d in channel_descriptors()]


def unsupported_channels() -> list[dict[str, Any]]:
    """The "⌀ not supported" rows — listed so the user is not left guessing, never clickable."""
    rows: list[dict[str, Any]] = []
    for name, label in _UNSUPPORTED_LOOKUPS:
        d = get_descriptor(name)
        if d is not None and d.channels and d.two_way:
            continue  # it IS supported — it belongs in the main list, not here
        reason = "one_way" if d is not None else "not_supported"
        rows.append(
            {
                "name": name,
                "label": label,
                "reason": reason,
                "reason_text": REASONS[reason],
                "has_entry": d is not None,  # one-way connectors stay in Connectors ▸ 工具
            }
        )
    return rows


def _probe_state(secrets: SecretStore) -> dict[str, dict[str, Any]]:
    return dict(secrets.get(_PROBE_KEY) or {})


def _record_probe(secrets: SecretStore, name: str, result: dict[str, Any]) -> None:
    state = _probe_state(secrets)
    state[name] = {
        "ok": bool(result.get("ok")),
        "identity": result.get("identity") or "",
        "reason": result.get("reason") or "",
        # The HTTP status travels with the code so the light can print the same sentence the CLI
        # printed, not just the short reason name (渠道面 2026-09-20 第二单).
        "status": result.get("status"),
        "at": result.get("checked_at") or "",
    }
    secrets.put(_PROBE_KEY, state)


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _scrub(text: str, creds: Optional[dict[str, Any]] = None) -> str:
    """Never let a credential ride out inside an error string."""
    out = str(text or "")
    for value in (creds or {}).values():
        value = str(value or "")
        if len(value) >= 8 and value in out:
            out = out.replace(value, "…")
    for kv_shape in _SECRET_KV_SHAPES:
        out = kv_shape.sub(r"\1…", out)
    for shape in _SECRET_SHAPES:
        out = shape.sub("…", out)
    return out


#: Text the service ships that means "your credential is not good" — Telegram's 404/401 body
#: ("Not Found", "Unauthorized"), Slack's `invalid_auth`, and the revocations around them.
_INVALID_CREDENTIAL_HINTS = (
    "unauthorized",
    "invalid_auth",
    "invalid_auth_token",
    "not_authed",
    "invalid_token",
    "invalid token",
    "token_revoked",
    "account_inactive",
    "not found",
    "bot_token_invalid",
    "app secret",
    "invalid app",
    "10003",
    "10004",
    "10014",
    "99991663",
    "99991664",
)

#: "the token is fine, the bot may not do this" — 403, missing scopes, and the ways a bot stops
#: being a member of the conversation.
_PERMISSION_HINTS = (
    "missing_scope",
    "not_allowed_token_type",
    "forbidden",
    "permission",
    "not_in_channel",
    "not a member",
    "not in the chat",
    "kicked",
    "bot was blocked",
    "chat not found",
    "channel_not_found",
    "user_not_found",
    "is not a member",
    "99991668",
    "99991672",
)

#: Nothing to do with the service's API: a proxy, a captive portal, a wrong base URL, a login page.
_BAD_RESPONSE_HINTS = (
    "expecting value",
    "jsondecode",
    "not json",
    "bad gateway",
    "html",
    "text/html",
    "captive",
    "cloudflare",
    "502",
    "503",
    "504",
)

#: The request never produced an answer: DNS, timeout, refused connection, TLS, proxy handshake.
_UNREACHABLE_HINTS = (
    "connect",
    "timed out",
    "timeout",
    "getaddrinfo",
    "nodename",
    "network",
    "unreachable",
    "temporary failure",
    "ssl",
    "refused",
    "disconnected",
    "connection reset",
    "remote protocol",
    "proxy",
)


def classify_failure(
    raw: str = "", *, status: Optional[int] = None, code: str = "", kind: str = ""
) -> str:
    """Map a provider failure onto one of the NAMED reasons (design §3.2-2).

    渠道面 2026-09-20 第二单 — the classifier reads the shape the REAL API has, not a pretty one
    a double invented:

    * ``invalid_token``      — HTTP 401/404 or "Not Found"/"Unauthorized"/``error_code`` 401|404.
      This is Telegram's response to a bad bot token (404 + ``{"ok":false,"error_code":404,
      "description":"Not Found"}``), and it is the commonest failure there is.
    * ``missing_permission`` — HTTP 403, missing scopes, or the bot no longer being a member.
    * ``unreachable``        — DNS/timeout/refused/TLS: the service was never reached.
    * ``bad_response``       — something answered that is not this service's own response.
    * ``unknown``            — the LAST resort, and never for a shape we can name.

    ``status``/``code``/``kind`` come from the validator (`ValidationResult`); ``raw`` is its
    short description of the body. All of them are facts from the wire — nothing here invents a
    verdict, and a shape we can name never reaches the fallback.
    """
    low = f"{raw or ''} {code or ''}".lower()
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None

    # 0. What the validator already knows about how the failure arrived (a body we could not read
    #    as this service's JSON is a bad_response no matter which status page it came with).
    if kind == "transport":
        return "unreachable"
    if kind == "not_json":
        return "bad_response"
    # 1. The status the service itself chose is the strongest signal there is: 401/404 is what
    #    Telegram answers for a bad bot token, 403 is what "the bot may not do this" looks like.
    if status in (401, 404):
        return "invalid_token"
    if status == 403:
        return "missing_permission"
    # 2. Something answered but it was not the service (proxy, captive portal, HTML login page).
    #    Checked before the transport words, because a proxy's own page says "proxy" too.
    if any(h in low for h in _BAD_RESPONSE_HINTS):
        return "bad_response"
    # 3. A transport failure: no HTTP answer exists to classify.
    if status is None and any(h in low for h in _UNREACHABLE_HINTS):
        return "unreachable"
    # 4. The words the service uses for a credential that is not good / not permitted.
    if any(h in low for h in _INVALID_CREDENTIAL_HINTS):
        return "invalid_token"
    if any(h in low for h in _PERMISSION_HINTS):
        return "missing_permission"
    # 5. Nothing recognizable: the fallback, and it still names the status we got.
    return "unknown"


def reason_text(
    reason: str, *, where: str = "", status: Optional[int] = None
) -> str:
    """The one sentence both surfaces print for a reason code (templates filled, never raw).

    The GUI prefers its own localized string for the same code with the same two values, so both
    surfaces say the same thing in their own language (and an unknown code still gets a sentence).
    """
    if reason == "unknown" and status is None:
        return UNKNOWN_WITHOUT_STATUS
    template = REASONS.get(reason) or REASONS["unknown"]
    return (
        template.replace("{where}", where or _WHERE_FALLBACK)
        .replace("{status}", str(status) if status is not None else "an unknown status")
    )


# --------------------------------------------------------------------------- #
# rows
# --------------------------------------------------------------------------- #
def _identity_of(entry: dict[str, Any]) -> str:
    """The public identity captured at connect time (never a secret)."""
    if entry.get("mode") == "relay":
        teams = entry.get("workspaces") or []
        if teams:
            names = [str(t.get("account") or t.get("team_id") or "?") for t in teams]
            return ", ".join(names[:3]) + ("…" if len(names) > 3 else "")
    return str(entry.get("account") or "")


def _contacts(secrets: SecretStore, d: ConnectorDescriptor, gateway=None) -> list[dict]:
    """Who we can actually send into: live recent senders first, then the ones we recorded.

    `recent` is the gateway's in-memory view (a message that arrived while the desktop was
    running); `learned_users` is what survived a restart. Both are identities, never tokens.
    """
    out: list[dict] = []
    seen: set[str] = set()
    if gateway is not None:
        try:
            for r in gateway.recent_senders(d.name) or []:
                key = str(r.get("target") or "")
                if not key or key in seen:
                    continue
                seen.add(key)
                out.append(
                    {
                        "user_id": r.get("user_id") or "",
                        "name": r.get("user_name") or r.get("user_id") or "?",
                        "target": key,
                        "live": True,
                    }
                )
        except Exception:  # a broken gateway must not take the channel page down
            pass
    profile = secrets.get(f"{d.name}:default") or {}
    for user_id, rec in (profile.get("learned_users") or {}).items():
        target = str((rec or {}).get("target") or "")
        if not target or target in seen:
            continue
        seen.add(target)
        out.append(
            {
                "user_id": user_id,
                "name": (rec or {}).get("name") or user_id,
                "target": target,
                "live": False,
            }
        )
    return out


def _channel_inbound_ready(name: str) -> bool:
    if name == "telegram":
        return telegram_inbound_available()
    if name in ("feishu", "slack"):
        return True
    return False


def _policy_for_row(
    secrets: SecretStore, name: str, override: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    profile = secrets.get(f"{name}:default") or {}
    src = override if isinstance(override, dict) else {}
    raw_dm = str(src.get("dm_policy") or profile.get("dm_policy") or DEFAULT_DM_POLICY).strip().lower()
    dm_policy = raw_dm if raw_dm in ("pairing", "allowlist") else DEFAULT_DM_POLICY
    raw_soul = str(src.get("soul_policy") or profile.get("soul_policy") or DEFAULT_SOUL_POLICY).strip().lower()
    soul_policy = raw_soul if raw_soul in ("local_soul", "mute_soul") else DEFAULT_SOUL_POLICY
    if "allow_soul_extraction" in src:
        allow_extract = bool(src["allow_soul_extraction"])
    elif "allow_soul_extraction" in profile:
        allow_extract = bool(profile["allow_soul_extraction"])
    else:
        allow_extract = DEFAULT_ALLOW_SOUL_EXTRACTION
    return {
        "dm_policy": dm_policy,
        "soul_policy": soul_policy,
        "allow_soul_extraction": allow_extract,
    }


def channel_row(
    secrets: SecretStore,
    d: ConnectorDescriptor,
    *,
    entries: Optional[dict] = None,
    gateway=None,
    pending_pairings: Optional[list[dict[str, Any]]] = None,
    policy: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """One row of the channel surface, generated from the descriptor + the stored profile."""
    entries = entries if entries is not None else {
        c["name"]: c for c in connector_list(secrets, gateway=gateway)
    }
    entry = entries.get(d.name) or {}
    configured = bool(entry.get("connected"))
    inbound = entry.get("inbound_status") or ""
    connected = configured and inbound not in {"unavailable", "not_listening"}
    identity = _identity_of(entry)
    probes = _probe_state(secrets)
    last = probes.get(d.name) or {}
    reason = last.get("reason") or ""
    last_status = last.get("status")
    if configured and last and not last.get("ok"):
        status = "needs_reauth"
    elif inbound == "unavailable":
        status = "disconnected"
        reason = "inbound_unavailable"
        last_status = None
    elif not configured:
        status = "disconnected"
    elif inbound == "not_listening":
        status = "disconnected"
        reason = "inbound_not_listening"
    elif last.get("ok"):
        status = "connected"
    else:
        status = "connected_unverified"

    contacts = _contacts(secrets, d, gateway)
    required = [f.to_dict() for f in d.fields if f.required]
    optional = [f.to_dict() for f in d.fields if not f.required]
    transport_meta = CHANNEL_TRANSPORTS.get(
        d.name, {"transport_mode": "websocket", "requires_public_ip": False}
    )
    pol = _policy_for_row(secrets, d.name, policy)
    return {
        "name": d.name,
        "title": d.title,
        "icon": d.icon,
        "blurb": d.blurb,
        "logo": d.logo,
        "brand_color": d.brand_color,
        "configured": configured,
        "connected": connected,
        "inbound_status": inbound,
        "inbound_ready": _channel_inbound_ready(d.name),
        "transport_mode": str(transport_meta["transport_mode"]),
        "requires_public_ip": bool(transport_meta["requires_public_ip"]),
        "pending_pairings": list(pending_pairings or []),
        "dm_policy": pol["dm_policy"],
        "soul_policy": pol["soul_policy"],
        "allow_soul_extraction": pol["allow_soul_extraction"],
        "identity": identity,
        "status": status,
        "status_reason": reason,
        "status_reason_text": (
            reason_text(
                reason,
                where=d.setup_url,
                status=last_status if isinstance(last_status, int) else None,
            )
            if reason
            else ""
        ),
        "status_http": last_status if isinstance(last_status, int) else None,
        "last_probe_at": last.get("at") or "",
        "required_fields": required,
        "optional_fields": optional,
        "instructions": list(d.instructions),
        "setup_url": d.setup_url,
        "docs": d.docs,
        # 默认零决策: the wizard never asks which employee/session to bind; the DEFAULT inbox and
        # the DEFAULT employee already own delivery (design §3.3). Binding stays available in the
        # folded advanced block, and the inbox side keeps living in Inbox ▸ Configure.
        "default_employee": entry.get("account") or "",
        "contacts": contacts,
        "contact": contacts[0] if contacts else None,
        "learned_users": dict(
            (secrets.get(f"{d.name}:default") or {}).get("learned_users") or {}
        ),
    }


def channel_catalog(
    secrets: SecretStore,
    *,
    gateway=None,
    pairings_by_channel: Optional[dict[str, list[dict[str, Any]]]] = None,
    policies_by_channel: Optional[dict[str, dict[str, Any]]] = None,
    default_dm_target: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Everything the channel surface renders, in one call (one shape for GUI and CLI)."""
    entries = {c["name"]: c for c in connector_list(secrets, gateway=gateway)}
    pairings_map = pairings_by_channel or {}
    policies_map = policies_by_channel or {}
    rows = [
        channel_row(
            secrets,
            d,
            entries=entries,
            gateway=gateway,
            pending_pairings=pairings_map.get(d.name) or [],
            policy=policies_map.get(d.name),
        )
        for d in channel_descriptors()
    ]
    out: dict[str, Any] = {"channels": rows, "unsupported": unsupported_channels()}
    if default_dm_target is not None:
        out["default_dm_target"] = dict(default_dm_target)
    else:
        out["default_dm_target"] = {
            "kind": "super_assistant",
            "session_id": None,
            "label": "超级助理",
        }
    return out


# --------------------------------------------------------------------------- #
# actions
# --------------------------------------------------------------------------- #
def _is_channel(name: str) -> bool:
    return name in set(channel_names())


def _creds_for(secrets: SecretStore, d: ConnectorDescriptor) -> dict[str, Any]:
    profile = secrets.get(f"{d.name}:default") or {}
    return {f.key: profile.get(f.key) for f in d.fields if profile.get(f.key)}


def _relay_team_creds(secrets: SecretStore, name: str) -> list[tuple[str, dict]]:
    """Managed Slack relay stores one token per workspace (`slack:team:*`), not on :default —
    so a probe of relay-mode Slack checks each workspace's own token. Manual Socket Mode has
    its tokens on :default and takes the ordinary path."""
    out: list[tuple[str, dict]] = []
    for meta in secrets.status():
        key = str(meta.get("profile") or "")
        if not key.startswith(f"{name}:team:"):
            continue
        profile = secrets.get(key) or {}
        if profile.get("bot_token"):
            out.append((key.split(":")[-1], {"bot_token": profile["bot_token"]}))
    return out


def probe(
    secrets: SecretStore, name: str, *, gateway=None, record: bool = True
) -> dict[str, Any]:
    """Call the channel's API for real and report the identity — or a named failure.

    Never a green light without an answer from the service (design §3.2-2, "不许假绿灯").
    """
    d = get_descriptor(name)
    if d is None or not _is_channel(name):
        return {
            "ok": False,
            "name": name,
            "reason": "not_a_channel",
            "message": REASONS["not_a_channel"],
            "checked_at": _now(),
        }
    creds = _creds_for(secrets, d)
    teams = _relay_team_creds(secrets, d.name) if d.name == "slack" else []
    # Managed relay (Slack) keeps its live tokens per workspace, so the workspaces ARE the
    # thing to check; a manual/single-workspace channel is checked with its own profile.
    candidates: list[tuple[str, dict]] = teams or ([("", creds)] if creds else [])
    if not candidates:
        return _probe_result(
            secrets, d, name, record=record, ok=False, reason="not_connected"
        )

    identity = ""
    failure: Optional[tuple[str, str, Optional[int], str]] = None
    for _scope, scope_creds in candidates:
        if d.validate is None:
            identity = identity or ""
            continue
        result = d.validate(scope_creds)
        if result.ok:
            identity = result.identity or identity
            failure = None
            break
        # The validator hands over the WIRE facts (status + the service's own error key); the
        # classifier names the cause from those, never from the provider's prose alone.
        failure = (
            result.error or "",
            classify_failure(
                result.error or "",
                status=result.status,
                code=result.code,
                kind=result.kind,
            ),
            result.status,
            result.code,
        )
    if failure is not None:
        raw, reason, status, code = failure
        return _probe_result(
            secrets,
            d,
            name,
            record=record,
            ok=False,
            reason=reason,
            detail=_scrub(raw, creds),
            status=status,
            code=code,
        )
    transport = ""
    if d.name == "telegram":
        transport = telegram_inbound_status(gateway)
    elif gateway is not None:
        try:
            transport = "listening" if gateway.is_wired(d.name) else "not_listening"
        except Exception:
            transport = ""
    return _probe_result(
        secrets,
        d,
        name,
        record=record,
        ok=True,
        identity=identity,
        transport=transport,
    )


def _probe_result(
    secrets: SecretStore,
    d: ConnectorDescriptor,
    name: str,
    *,
    record: bool,
    ok: bool,
    reason: str = "",
    identity: str = "",
    detail: str = "",
    transport: str = "",
    status: Optional[int] = None,
    code: str = "",
) -> dict[str, Any]:
    out = {
        "ok": ok,
        "name": name,
        "identity": identity,
        "reason": "" if ok else reason,
        # The headline is OUR sentence for the code (with the channel's own credential page and
        # the real HTTP status in it). The provider's prose stays in `detail` — labelled as the
        # raw service line in both surfaces, never as the thing the user is supposed to read.
        "message": "" if ok else reason_text(reason, where=d.setup_url, status=status),
        "detail": detail,
        "status": status,
        "code": code,
        "transport": transport,
        "checked_at": _now(),
    }
    if record:
        try:
            _record_probe(secrets, name, out)
        except Exception:  # the check itself must not fail on a state write
            pass
    return out


def _target_for(
    secrets: SecretStore, d: ConnectorDescriptor, gateway=None, override: Optional[str] = None
) -> Optional[str]:
    if override:
        return override
    contacts = _contacts(secrets, d, gateway)
    return str(contacts[0]["target"]) if contacts else None


def test_message(
    secrets: SecretStore,
    name: str,
    *,
    text: Optional[str] = None,
    target: Optional[str] = None,
    gateway=None,
    senders: Optional[dict] = None,
) -> dict[str, Any]:
    """Send one real message into the channel — the thing that turns "configured" into "works"."""
    from .tools import make_send_message_tool

    d = get_descriptor(name)
    if d is None or not _is_channel(name):
        return {
            "ok": False,
            "reason": "not_a_channel",
            "error": REASONS["not_a_channel"],
            "message": REASONS["not_a_channel"],
        }
    profile = secrets.get(f"{name}:default") or {}
    has_creds = bool(profile.get("bot_token")) or bool(
        profile.get("app_id") and profile.get("app_secret")
    )
    if not has_creds and not _relay_team_creds(secrets, name):
        return {
            "ok": False,
            "reason": "not_connected",
            "error": REASONS["not_connected"],
            "message": REASONS["not_connected"],
        }
    outbound_only = d.name == "telegram" and telegram_inbound_status(gateway) != "listening"
    resolved = _target_for(secrets, d, gateway, override=target)
    if not resolved:
        reason = "no_outbound_contact" if outbound_only else "no_contact"
        return {
            "ok": False,
            "reason": reason,
            "error": REASONS[reason],
            "message": REASONS[reason],
        }
    body = text or (OUTBOUND_TEST_TEXT if outbound_only else DEFAULT_TEST_TEXT)
    tool = make_send_message_tool(secrets, senders=senders)
    result = tool(target=resolved, text=body)
    if result.get("ok"):
        return {
            "ok": True,
            "target": resolved,
            "text": body,
            "message_id": result.get("message_id") or "",
            "transport": "sent",
        }
    raw = str(result.get("error") or "")
    # The same classifier as the probe: a revoked token that stops a SEND is still an
    # invalid_token, not a nameless "send failed" (第二单: one chain, one classification).
    reason = classify_failure(
        raw,
        status=result.get("status"),
        code=result.get("code") or "",
        kind=result.get("kind") or "",
    )
    if reason == "unknown":
        reason = "send_failed"
    scrubbed = _scrub(raw, _creds_for(secrets, d))
    return {
        "ok": False,
        "reason": reason,
        "target": resolved,
        "text": body,
        "error": scrubbed,
        "message": reason_text(reason, where=d.setup_url, status=result.get("status")),
        "status": result.get("status"),
        "detail": scrubbed,
    }


def add(secrets: SecretStore, name: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Connect a channel — the SAME setup path the Connectors page uses (real validation)."""
    d = get_descriptor(name)
    if d is None or not _is_channel(name):
        return {"ok": False, "error": REASONS["not_a_channel"]}
    result = connect_connector(secrets, name, fields)
    if not result.get("ok"):
        result["error"] = _scrub(str(result.get("error") or ""), fields)
        # A failure the SERVICE gave us is named like every other one on this surface; a failure
        # of the FORM (an empty required field) is not the service's fault and is never blamed on
        # it. Either way the user gets a sentence they can act on.
        if result.get("stage") == "validate":
            reason = classify_failure(
                result.get("error") or "",
                status=result.get("status"),
                code=result.get("code") or "",
                kind=result.get("kind") or "",
            )
        else:
            reason = "missing_fields"
        result["reason"] = reason
        result["message"] = reason_text(
            reason, where=d.setup_url, status=result.get("status")
        )
        return result
    # The credential check and the inbound listener state are separate facts.
    _record_probe(
        secrets,
        name,
        {
            "ok": True,
            "identity": result.get("account") or "",
            "checked_at": _now(),
        },
    )
    return result


def remove(secrets: SecretStore, name: str) -> dict[str, Any]:
    """Disconnect a channel and drop its probe state (no residue claiming it was verified)."""
    d = get_descriptor(name)
    if d is None or not _is_channel(name):
        return {"ok": False, "error": REASONS["not_a_channel"]}
    result = disconnect_connector(secrets, name)
    state = _probe_state(secrets)
    if state.pop(name, None) is not None:
        secrets.put(_PROBE_KEY, state)
    return result


def redact(value: str, creds: Optional[dict[str, Any]] = None) -> str:
    """Public helper: the same scrub the probe uses (used by the CLI before printing)."""
    return _scrub(value, creds)
