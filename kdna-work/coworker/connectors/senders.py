"""Stateless outbound senders — one-shot HTTP POSTs, no SDK, no live connection.

These power the `send_message` tool (and the super-agent's replies). Both Telegram and
Slack outbound are simple HTTP calls, so we use a synchronous `httpx` client and avoid the
heavy SDKs (those are only needed for the inbound listeners). Sync fits the ToolRegistry's
`execute` contract (the engine runs it in a thread).

A `Sender` is `(token, chat_id, text, thread_id) -> SendResult`. The registry is swappable so
tests inject fakes — no network.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable, Optional

from .base import SendResult

Sender = Callable[[str, str, str, Optional[str]], SendResult]

_TIMEOUT = 30.0


def _slack_api_base() -> str:
    """Web API base URL. `SLACK_API_URL` (trailing slash) lets tests / the FakeSlack harness
    redirect outbound sends to a local fake. See platform/docs/FAKE-SLACK-SPEC.md."""
    return os.environ.get("SLACK_API_URL", "https://slack.com/api/")


def _telegram_api_base() -> str:
    """Telegram Bot API base URL, WITHOUT the token. `TELEGRAM_API_URL` (no trailing slash)
    lets tests / the FakeTelegram harness redirect every call — outbound sends, the connect-time
    validation and the inbound long-poll — to a local double, exactly like `SLACK_API_URL` does
    for Slack. Default ("https://api.telegram.org/bot") is the real service."""
    return (os.environ.get("TELEGRAM_API_URL") or "https://api.telegram.org/bot").rstrip("/")


def _resolve_telegram_auth(
    token: str, proxy_url: Optional[str] = None
) -> tuple[str, Optional[str]]:
    """Unpack either a plain bot token or a JSON ``{"bot_token", "proxy_url"}`` bundle."""
    raw = str(token or "").strip()
    eff_proxy = str(proxy_url or "").strip() or None
    if raw.startswith("{"):
        try:
            creds = json.loads(raw)
        except ValueError:
            creds = None
        if isinstance(creds, dict) and creds.get("bot_token"):
            raw = str(creds["bot_token"]).strip()
            if not eff_proxy and creds.get("proxy_url"):
                eff_proxy = str(creds["proxy_url"]).strip() or None
    return raw, eff_proxy


def _telegram_post_json(
    token: str,
    method: str,
    payload: dict,
    *,
    proxy_url: Optional[str] = None,
    timeout: float = _TIMEOUT,
) -> SendResult:
    import httpx

    from .telegram_poll import scrub_telegram_secrets

    bot_token, eff_proxy = _resolve_telegram_auth(token, proxy_url)
    url = f"{_telegram_api_base()}{bot_token}/{method}"
    resp = None
    try:
        if eff_proxy:
            with httpx.Client(proxy=eff_proxy, timeout=timeout) as client:
                resp = client.post(url, json=payload)
        else:
            resp = httpx.post(url, json=payload, timeout=timeout)
        data = resp.json()
    except Exception as exc:  # network / decode
        # Keep the wire facts: a JSON decode error means something ELSE answered (a proxy or a
        # captive portal), which the channel surface names instead of echoing it (第二单).
        return SendResult(
            False,
            error=scrub_telegram_secrets(
                f"{type(exc).__name__}: {exc}", token=bot_token
            ),
            status=getattr(resp, "status_code", None) if resp is not None else None,
            kind="not_json" if isinstance(exc, ValueError) else "transport",
        )
    if isinstance(data, dict) and data.get("ok"):
        result = data.get("result")
        mid = str(result.get("message_id")) if isinstance(result, dict) and result.get("message_id") is not None else None
        return SendResult(True, message_id=mid)
    desc = (
        str(data.get("description") or f"telegram {method} failed")
        if isinstance(data, dict)
        else f"telegram {method} failed"
    )
    return SendResult(
        False,
        error=scrub_telegram_secrets(desc, token=bot_token),
        status=getattr(resp, "status_code", None),
        code=str(data.get("error_code") or "") if isinstance(data, dict) else "",
    )


def _send_telegram(
    token: str,
    chat_id: str,
    text: str,
    thread_id: Optional[str] = None,
    *,
    proxy_url: Optional[str] = None,
) -> SendResult:
    payload: dict = {"chat_id": chat_id, "text": text}
    # Telegram's General forum topic is thread_id "1", which sendMessage rejects → omit it.
    if thread_id and thread_id != "1":
        try:
            payload["message_thread_id"] = int(thread_id)
        except ValueError:
            pass
    return _telegram_post_json(
        token, "sendMessage", payload, proxy_url=proxy_url
    )


def _telegram_inline_keyboard(buttons) -> list[list[dict]]:
    """Lay out buttons into Telegram inline_keyboard rows (up to 2 per row)."""
    items = [
        {
            "text": str(b.label)[:64],
            "callback_data": str(b.value),
        }
        for b in (buttons or ())
    ]
    if not items:
        return []
    return [items[i : i + 2] for i in range(0, len(items), 2)]


def _send_telegram_interactive(
    token: str,
    chat_id: str,
    text: str,
    buttons,
    thread_id: Optional[str] = None,
    *,
    proxy_url: Optional[str] = None,
) -> SendResult:
    payload: dict = {"chat_id": chat_id, "text": text}
    if thread_id and thread_id != "1":
        try:
            payload["message_thread_id"] = int(thread_id)
        except ValueError:
            pass
    rows = _telegram_inline_keyboard(buttons)
    if rows:
        payload["reply_markup"] = {"inline_keyboard": rows}
    return _telegram_post_json(
        token, "sendMessage", payload, proxy_url=proxy_url
    )


def _send_slack(
    token: str, chat_id: str, text: str, thread_id: Optional[str] = None
) -> SendResult:
    import httpx

    from .slack_addr import split

    # A managed-relay chat_id is team-qualified ("T…/C…"); Slack's API wants the
    # bare channel. The per-team token is selected by the caller (send_message).
    _team, chat_id = split(chat_id)
    payload: dict = {"channel": chat_id, "text": text}
    if thread_id:
        payload["thread_ts"] = thread_id
    try:
        resp = httpx.post(
            f"{_slack_api_base()}chat.postMessage",
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
            timeout=_TIMEOUT,
        )
        data = resp.json()
    except Exception as exc:
        return SendResult(
            False,
            error=f"{type(exc).__name__}: {exc}",
            status=getattr(resp, "status_code", None) if resp is not None else None,
            kind="not_json" if isinstance(exc, ValueError) else "transport",
        )
    if data.get("ok"):
        return SendResult(True, message_id=data.get("ts"))
    err = data.get("error") or "slack send failed"
    if err == "not_in_channel":
        err = "not_in_channel — invite @kdna-work to the channel in Slack, then retry"
    return SendResult(
        False, error=err, status=resp.status_code, code=str(data.get("error") or "")
    )


def _slack_blocks(text: str, buttons) -> list[dict]:
    """A Block Kit message: a text section + a row of action buttons (action_id `ocw_<i>`,
    value = the encoded item id + resolution)."""
    blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    if buttons:
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": b.label[:75]},
                        "value": b.value,
                        "action_id": f"ocw_{i}",
                    }
                    for i, b in enumerate(buttons)
                ],
            }
        )
    return blocks


def _send_slack_interactive(
    token: str, chat_id: str, text: str, buttons, thread_id: Optional[str] = None
) -> SendResult:
    import httpx

    from .slack_addr import split

    _team, chat_id = split(chat_id)
    payload: dict = {
        "channel": chat_id,
        "text": text,
        "blocks": _slack_blocks(text, buttons),
    }
    if thread_id:
        payload["thread_ts"] = thread_id
    try:
        resp = httpx.post(
            f"{_slack_api_base()}chat.postMessage",
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
            timeout=_TIMEOUT,
        )
        data = resp.json()
    except Exception as exc:
        return SendResult(False, error=str(exc))
    if data.get("ok"):
        return SendResult(True, message_id=data.get("ts"))
    return SendResult(False, error=data.get("error") or "slack send failed")


def _resolve_feishu_auth(
    token: str,
) -> tuple[Optional[str], str, str, Optional[SendResult]]:
    """Resolve ``(tenant_access_token, api_base, app_secret, error_result)`` from a sender token.

    Accepts either a JSON bundle ``{"app_id", "app_secret", "domain"}`` (produced by
    ``tools._resolve_token`` / ``FeishuAdapter``) or a direct bearer ``tenant_access_token``.
    """
    from .feishu import (
        FeishuAuthError,
        feishu_api_base,
        fetch_tenant_access_token,
        scrub_feishu_secrets,
    )

    raw = str(token or "").strip()
    if raw.startswith("{"):
        try:
            creds = json.loads(raw)
        except ValueError:
            creds = None
        if isinstance(creds, dict) and creds.get("app_id") and creds.get("app_secret"):
            app_id = str(creds["app_id"]).strip()
            app_secret = str(creds["app_secret"]).strip()
            domain = str(creds.get("domain") or "feishu").strip() or "feishu"
            try:
                tat, _exp = fetch_tenant_access_token(
                    app_id, app_secret, domain=domain
                )
            except FeishuAuthError as exc:
                return (
                    None,
                    feishu_api_base(domain),
                    app_secret,
                    SendResult(
                        False,
                        error=scrub_feishu_secrets(str(exc), app_secret=app_secret),
                        status=exc.status,
                        code=exc.code,
                        kind=exc.kind,
                    ),
                )
            return tat, feishu_api_base(domain), app_secret, None
    return raw, feishu_api_base("feishu"), "", None


def _feishu_receive_id_type(chat_id: str) -> str:
    cid = str(chat_id or "").strip()
    if cid.startswith("ou_"):
        return "open_id"
    if cid.startswith("on_"):
        return "union_id"
    return "chat_id"


def _send_feishu(
    token: str, chat_id: str, text: str, thread_id: Optional[str] = None
) -> SendResult:
    import httpx

    from .feishu import scrub_feishu_secrets

    tat, base, app_secret, auth_err = _resolve_feishu_auth(token)
    if auth_err is not None or not tat:
        return auth_err or SendResult(False, error="missing Feishu credentials")

    headers = {"Authorization": f"Bearer {tat}"}
    content = json.dumps({"text": text}, ensure_ascii=False)
    resp = None
    try:
        if thread_id and str(thread_id).startswith("om_"):
            resp = httpx.post(
                f"{base}/open-apis/im/v1/messages/{thread_id}/reply",
                headers=headers,
                json={
                    "msg_type": "text",
                    "content": content,
                    "reply_in_thread": True,
                },
                timeout=_TIMEOUT,
            )
        else:
            receive_id_type = _feishu_receive_id_type(chat_id)
            resp = httpx.post(
                f"{base}/open-apis/im/v1/messages",
                params={"receive_id_type": receive_id_type},
                headers=headers,
                json={
                    "receive_id": chat_id,
                    "msg_type": "text",
                    "content": content,
                },
                timeout=_TIMEOUT,
            )
        data = resp.json()
    except Exception as exc:
        return SendResult(
            False,
            error=scrub_feishu_secrets(
                f"{type(exc).__name__}: {exc}", app_secret=app_secret, token=tat
            ),
            status=getattr(resp, "status_code", None) if resp is not None else None,
            kind="not_json" if isinstance(exc, ValueError) else "transport",
        )
    if isinstance(data, dict) and data.get("code") == 0:
        msg_id = str((data.get("data") or {}).get("message_id") or "")
        return SendResult(True, message_id=msg_id)
    err_msg = (
        str(data.get("msg") or "feishu send failed")
        if isinstance(data, dict)
        else "feishu send failed"
    )
    err_code = str(data.get("code") or "") if isinstance(data, dict) else ""
    return SendResult(
        False,
        error=scrub_feishu_secrets(err_msg, app_secret=app_secret, token=tat),
        status=getattr(resp, "status_code", None),
        code=err_code,
    )


def _feishu_interactive_card(text: str, buttons, *, title: str = "KDNA Work 审批请求") -> dict:
    """Build a Feishu interactive card carrying body, reply instruction, and action buttons."""
    elements: list[dict] = [
        {
            "tag": "markdown",
            "content": text,
        }
    ]
    if buttons:
        actions: list[dict] = []
        for idx, btn in enumerate(buttons):
            label = str(btn.label)[:40]
            btn_type = "primary" if idx == 0 else ("danger" if "拒绝" in label or "deny" in label.lower() else "default")
            actions.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": label},
                    "type": btn_type,
                    "value": {"ocw_value": str(btn.value)},
                }
            )
        elements.append({"tag": "action", "actions": actions})
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": title[:80]},
        },
        "elements": elements,
    }


def _send_feishu_interactive(
    token: str,
    chat_id: str,
    text: str,
    buttons,
    thread_id: Optional[str] = None,
    *,
    title: str = "KDNA Work 审批请求",
) -> SendResult:
    """Send an interactive card to Feishu/Lark (falling back cleanly to text if rejected)."""
    import httpx

    from .feishu import scrub_feishu_secrets

    tat, base, app_secret, auth_err = _resolve_feishu_auth(token)
    if auth_err is not None or not tat:
        return auth_err or SendResult(False, error="missing Feishu credentials")

    headers = {"Authorization": f"Bearer {tat}"}
    card_content = json.dumps(
        _feishu_interactive_card(text, buttons, title=title), ensure_ascii=False
    )
    resp = None
    try:
        if thread_id and str(thread_id).startswith("om_"):
            resp = httpx.post(
                f"{base}/open-apis/im/v1/messages/{thread_id}/reply",
                headers=headers,
                json={
                    "msg_type": "interactive",
                    "content": card_content,
                    "reply_in_thread": True,
                },
                timeout=_TIMEOUT,
            )
        else:
            resp = httpx.post(
                f"{base}/open-apis/im/v1/messages",
                params={"receive_id_type": _feishu_receive_id_type(chat_id)},
                headers=headers,
                json={
                    "receive_id": chat_id,
                    "msg_type": "interactive",
                    "content": card_content,
                },
                timeout=_TIMEOUT,
            )
        data = resp.json()
    except Exception as exc:
        return SendResult(
            False,
            error=scrub_feishu_secrets(
                f"{type(exc).__name__}: {exc}", app_secret=app_secret, token=tat
            ),
            status=getattr(resp, "status_code", None) if resp is not None else None,
            kind="not_json" if isinstance(exc, ValueError) else "transport",
        )
    if isinstance(data, dict) and data.get("code") == 0:
        msg_id = str((data.get("data") or {}).get("message_id") or "")
        return SendResult(True, message_id=msg_id)
    err_msg = (
        str(data.get("msg") or "feishu card send failed")
        if isinstance(data, dict)
        else "feishu card send failed"
    )
    return SendResult(
        False,
        error=scrub_feishu_secrets(err_msg, app_secret=app_secret, token=tat),
        status=getattr(resp, "status_code", None),
        code=str(data.get("code") or "") if isinstance(data, dict) else "",
    )


DEFAULT_SENDERS: dict[str, Sender] = {
    "telegram": _send_telegram,
    "slack": _send_slack,
    "feishu": _send_feishu,
}


# -- file upload (§34 / UX-016) --------------------------------------------------------
# A FileSender is (token, chat_id, thread_id, filename, data, title, comment) -> SendResult.
FileSender = Callable[
    [str, str, Optional[str], str, bytes, Optional[str], Optional[str]], SendResult
]


def _send_slack_file(
    token: str,
    chat_id: str,
    thread_id: Optional[str],
    filename: str,
    data: bytes,
    title: Optional[str] = None,
    comment: Optional[str] = None,
) -> SendResult:
    """files_upload_v2 (the only non-deprecated path): reserve an upload URL, PUT the
    bytes, then complete into the channel/thread. Slack renders its own previews for
    pdf/csv/images — that's the whole point of sending the file instead of a thumbnail.
    """
    import httpx

    from .slack_addr import split

    _team, chat_id = split(chat_id)
    headers = {"Authorization": f"Bearer {token}"}
    try:
        resp = httpx.post(
            f"{_slack_api_base()}files.getUploadURLExternal",
            headers=headers,
            data={"filename": filename, "length": str(len(data))},
            timeout=_TIMEOUT,
        )
        got = resp.json()
        if not got.get("ok"):
            return SendResult(
                False, error=got.get("error") or "slack upload-url failed"
            )
        up = httpx.post(
            got["upload_url"],
            files={"file": (filename, data)},
            timeout=max(_TIMEOUT, 120.0),
        )
        if up.status_code != 200:
            return SendResult(False, error=f"slack upload failed ({up.status_code})")
        complete: dict = {
            "files": [{"id": got["file_id"], "title": title or filename}],
            "channel_id": chat_id,
        }
        if thread_id:
            complete["thread_ts"] = thread_id
        if comment:
            complete["initial_comment"] = comment
        resp = httpx.post(
            f"{_slack_api_base()}files.completeUploadExternal",
            headers=headers,
            json=complete,
            timeout=_TIMEOUT,
        )
        data_out = resp.json()
    except Exception as exc:  # network / decode
        return SendResult(False, error=str(exc))
    if data_out.get("ok"):
        return SendResult(True, message_id=got["file_id"])
    return SendResult(False, error=data_out.get("error") or "slack file send failed")


_FEISHU_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})
_FEISHU_FILE_TYPES = {
    ".opus": "opus",
    ".mp4": "mp4",
    ".pdf": "pdf",
    ".doc": "doc",
    ".docx": "doc",
    ".xls": "xls",
    ".xlsx": "xls",
    ".ppt": "ppt",
    ".pptx": "ppt",
}


def _send_feishu_file(
    token: str,
    chat_id: str,
    thread_id: Optional[str],
    filename: str,
    data: bytes,
    title: Optional[str] = None,
    comment: Optional[str] = None,
) -> SendResult:
    """Upload an image or document to Feishu/Lark and post it to ``chat_id``."""
    import httpx

    from .feishu import scrub_feishu_secrets

    tat, base, app_secret, auth_err = _resolve_feishu_auth(token)
    if auth_err is not None or not tat:
        return auth_err or SendResult(False, error="missing Feishu credentials")

    headers = {"Authorization": f"Bearer {tat}"}
    ext = Path(filename).suffix.lower()
    is_image = ext in _FEISHU_IMAGE_EXTS
    resp = None
    try:
        if is_image:
            resp = httpx.post(
                f"{base}/open-apis/im/v1/images",
                headers=headers,
                data={"image_type": "message"},
                files={"image": (filename, data)},
                timeout=max(_TIMEOUT, 120.0),
            )
            up = resp.json()
            if not isinstance(up, dict) or up.get("code") != 0:
                msg = (up.get("msg") if isinstance(up, dict) else None) or "feishu image upload failed"
                return SendResult(
                    False,
                    error=scrub_feishu_secrets(str(msg), app_secret=app_secret, token=tat),
                    status=resp.status_code,
                    code=str(up.get("code") or "") if isinstance(up, dict) else "",
                )
            key = str((up.get("data") or {}).get("image_key") or "")
            msg_type = "image"
            content = json.dumps({"image_key": key})
        else:
            file_type = _FEISHU_FILE_TYPES.get(ext, "stream")
            resp = httpx.post(
                f"{base}/open-apis/im/v1/files",
                headers=headers,
                data={"file_type": file_type, "file_name": title or filename},
                files={"file": (filename, data)},
                timeout=max(_TIMEOUT, 120.0),
            )
            up = resp.json()
            if not isinstance(up, dict) or up.get("code") != 0:
                msg = (up.get("msg") if isinstance(up, dict) else None) or "feishu file upload failed"
                return SendResult(
                    False,
                    error=scrub_feishu_secrets(str(msg), app_secret=app_secret, token=tat),
                    status=resp.status_code,
                    code=str(up.get("code") or "") if isinstance(up, dict) else "",
                )
            key = str((up.get("data") or {}).get("file_key") or "")
            msg_type = "file"
            content = json.dumps({"file_key": key})

        if thread_id and str(thread_id).startswith("om_"):
            resp = httpx.post(
                f"{base}/open-apis/im/v1/messages/{thread_id}/reply",
                headers=headers,
                json={"msg_type": msg_type, "content": content, "reply_in_thread": True},
                timeout=_TIMEOUT,
            )
        else:
            resp = httpx.post(
                f"{base}/open-apis/im/v1/messages",
                params={"receive_id_type": _feishu_receive_id_type(chat_id)},
                headers=headers,
                json={"receive_id": chat_id, "msg_type": msg_type, "content": content},
                timeout=_TIMEOUT,
            )
        sent = resp.json()
    except Exception as exc:
        return SendResult(
            False,
            error=scrub_feishu_secrets(
                f"{type(exc).__name__}: {exc}", app_secret=app_secret, token=tat
            ),
            status=getattr(resp, "status_code", None) if resp is not None else None,
            kind="not_json" if isinstance(exc, ValueError) else "transport",
        )

    if isinstance(sent, dict) and sent.get("code") == 0:
        msg_id = str((sent.get("data") or {}).get("message_id") or key)
        if comment:
            _send_feishu(token, chat_id, comment, thread_id)
        return SendResult(True, message_id=msg_id)
    err_msg = (
        str(sent.get("msg") or "feishu file send failed")
        if isinstance(sent, dict)
        else "feishu file send failed"
    )
    return SendResult(
        False,
        error=scrub_feishu_secrets(err_msg, app_secret=app_secret, token=tat),
        status=getattr(resp, "status_code", None),
        code=str(sent.get("code") or "") if isinstance(sent, dict) else "",
    )


def _send_telegram_file(
    token: str,
    chat_id: str,
    thread_id: Optional[str],
    filename: str,
    data: bytes,
    title: Optional[str] = None,
    comment: Optional[str] = None,
    *,
    proxy_url: Optional[str] = None,
) -> SendResult:
    """Upload a document/image to Telegram via ``sendDocument`` (pure-httpx)."""
    import httpx

    from .telegram_poll import scrub_telegram_secrets

    bot_token, eff_proxy = _resolve_telegram_auth(token, proxy_url)
    url = f"{_telegram_api_base()}{bot_token}/sendDocument"
    form: dict[str, str] = {"chat_id": str(chat_id)}
    if thread_id and thread_id != "1":
        try:
            form["message_thread_id"] = str(int(thread_id))
        except ValueError:
            pass
    caption = (comment or "").strip() or ((title or "").strip() if title and title != filename else "")
    if caption:
        form["caption"] = caption[:1024]
    resp = None
    try:
        upload_timeout = max(_TIMEOUT, 120.0)
        if eff_proxy:
            with httpx.Client(proxy=eff_proxy, timeout=upload_timeout) as client:
                resp = client.post(
                    url,
                    data=form,
                    files={"document": (filename, data)},
                )
        else:
            resp = httpx.post(
                url,
                data=form,
                files={"document": (filename, data)},
                timeout=upload_timeout,
            )
        out = resp.json()
    except Exception as exc:
        return SendResult(
            False,
            error=scrub_telegram_secrets(
                f"{type(exc).__name__}: {exc}", token=bot_token
            ),
            status=getattr(resp, "status_code", None) if resp is not None else None,
            kind="not_json" if isinstance(exc, ValueError) else "transport",
        )
    if isinstance(out, dict) and out.get("ok"):
        msg_id = str((out.get("result") or {}).get("message_id") or "")
        return SendResult(True, message_id=msg_id)
    desc = (
        str(out.get("description") or "telegram file send failed")
        if isinstance(out, dict)
        else "telegram file send failed"
    )
    return SendResult(
        False,
        error=scrub_telegram_secrets(desc, token=bot_token),
        status=getattr(resp, "status_code", None),
        code=str(out.get("error_code") or "") if isinstance(out, dict) else "",
    )


DEFAULT_FILE_SENDERS: dict[str, FileSender] = {
    "slack": _send_slack_file,
    "feishu": _send_feishu_file,
    "telegram": _send_telegram_file,
}
