"""The direct item-body channel, and the **explicit** switch that lends it to a local network.

阶段 6 moved the item body off the relay: the frozen frame boundary forbids a body (and every
N1–N8 name) at any depth on both sides, so the body travels a **separate, narrow request** from the
phone straight to this desktop — ``GET /mobile/inbox/items/{item_id}/body`` — authenticated with the
device access token the phone already holds. Until now that route existed only on the local
sidecar, which binds loopback, so a phone could not reach it at all.

阶段 7 (单 A) adds the missing half of that decision: one **explicit** switch that publishes
**only this one route** on **one** local network interface.

Design rules, in order of precedence:

1. **The default stays closed.** ``KDNWORK_MOBILE_DIRECT_BIND`` unset, empty, or anything other
   than the exact word ``lan`` leaves the desktop exactly as it was: one loopback listener, no
   second socket. A typo therefore fails closed, and the startup line names the value it did not
   recognise instead of guessing.
2. **One route, one interface.** The listener is a *separate* ASGI app carrying exactly one route:
   the body route. Pointing the GUI sidecar at a LAN address would publish the whole control plane
   (sessions, tools, shell, connectors) on the same wire. The body is the only thing a phone needs,
   so it is the only thing the LAN listener can answer — the GUI's routes do not exist on it.
3. **Authentication does not change.** The route runs the same device gate the frame path runs
   (``SessionManager.devices.verify_access``: issuer signature against the installed anchor set,
   plus this machine's own roster re-read per request). The switch changes *reachability*, never
   *authority*. No refusal code is added for the LAN listener.
4. **The body still touches nothing durable.** The response is ``no-store``, access logging is off,
   and the audit row is metadata only (``action="body"``, device/item/result). The body — and any
   preview or length of it — is never written to a log, an audit row, or a file.
"""

from __future__ import annotations

import os
import re
import socket
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any, Mapping, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..devices import DeviceAuthError
from ..edge.judgment_authorization import has_mobile_judgment_authorization
from ..inbox import KIND_NOTIFICATION, InboxItem
from ..product_config import packaged_companion_disabled
from ..projects.delivery import DeliveryError, _declarations
from ..task_judgment import MODE_SELECTED, validate_binding
from ..tasks import (
    MODE_WORKSPACE_ACTIVE,
    STATE_ANSWERED,
    TASK_SOURCE_MOBILE,
    TERMINAL_STATES,
    TaskRecord,
    task_id_from_item_id,
    task_session_id,
)

#: The one path a body is served on. Deliberately outside the versioned control-plane prefix: it is
#: not part of the OpenAI-compatible surface the GUI talks to, and a device route named after an API
#: generation would be exactly the kind of name the workspace naming gate forbids.
DIRECT_BODY_ROUTE = "/mobile/inbox/items/{item_id}/body"
DIRECT_BODY_PATH_RE = re.compile(r"^/mobile/inbox/items/[^/]+/body$")

#: The switch. Only the literal ``lan`` opens the second listener; everything else is "closed".
ENV_BIND = "KDNWORK_MOBILE_DIRECT_BIND"
#: Optional: pin the exact local address to publish on. Default = this machine's own LAN address.
ENV_ADDRESS = "KDNWORK_MOBILE_DIRECT_ADDRESS"
#: Optional: the published port. Default = :data:`DEFAULT_LAN_PORT`.
ENV_PORT = "KDNWORK_MOBILE_DIRECT_PORT"

BIND_LOOPBACK = "loopback"
BIND_LAN = "lan"

#: Fixed on purpose. The desktop shell runs its sidecar on a *random* free port, so a phone could
#: never be configured against it; the published address has to be stable to be typed into the app.
DEFAULT_LAN_PORT = 8787

#: TEST-NET-1. A UDP ``connect`` to it transmits nothing — it only asks the kernel which local
#: address the routing table would use, which is this machine's own address on its active network.
_ROUTE_PROBE = ("192.0.2.1", 9)


@dataclass(frozen=True)
class DirectBind:
    """What the environment asked for, and what the desktop will actually do about it."""

    #: The raw switch value (empty when unset), so evidence can quote exactly what was read.
    requested: str
    #: ``loopback`` (closed, the default) or ``lan`` (one published route).
    mode: str
    #: The address that will be published on. ``None`` whenever ``mode`` is ``loopback``.
    address: Optional[str]
    #: The port that would be published (always parsed, even when closed — it is evidence).
    port: int
    #: One line, in the operator's language, saying what happened and why.
    reason: str

    @property
    def enabled(self) -> bool:
        return self.mode == BIND_LAN


def _parse_port(raw: Optional[str]) -> int:
    text = (raw or "").strip()
    if not text:
        return DEFAULT_LAN_PORT
    try:
        value = int(text)
    except ValueError:
        return DEFAULT_LAN_PORT
    return value if 1 <= value <= 65535 else DEFAULT_LAN_PORT


def _primary_lan_address() -> str:
    """This machine's own address on the network it would use for outbound traffic.

    Nothing is contacted: the UDP ``connect`` only performs a routing lookup, and no packet leaves
    the machine. Falls back to resolving the host name, then to "" — an empty answer closes the
    switch rather than opening it on a guessed address.
    """
    candidate = ""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.settimeout(0.3)
            probe.connect(_ROUTE_PROBE)
            candidate = probe.getsockname()[0]
    except OSError:
        candidate = ""
    if candidate and not candidate.startswith("127."):
        return candidate
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = info[4][0]
            if address and not address.startswith("127."):
                return address
    except OSError:
        pass
    return ""


def resolve_direct_bind(env: Optional[Mapping[str, str]] = None) -> DirectBind:
    """Read the switch. Fail closed on anything that is not exactly ``lan``.

    ``env`` defaults to the process environment and is injectable so tests can pin every branch
    without mutating global state.
    """
    source: Mapping[str, str] = os.environ if env is None else env
    requested = (source.get(ENV_BIND) or "").strip()
    port = _parse_port(source.get(ENV_PORT))
    if requested.lower() != BIND_LAN:
        if not requested:
            reason = (
                f"默认关闭：未设置 {ENV_BIND}，正文通道只在 127.0.0.1 上可达（手机到不了）"
            )
        else:
            reason = (
                f"默认关闭：{ENV_BIND}={requested!r} 不是 'lan'，按关闭处理（只认这一个值，"
                "拼写错误一律不开）"
            )
        return DirectBind(
            requested=requested, mode=BIND_LOOPBACK, address=None, port=port, reason=reason
        )
    pinned = (source.get(ENV_ADDRESS) or "").strip()
    address = pinned or _primary_lan_address()
    if not address:
        return DirectBind(
            requested=requested,
            mode=BIND_LOOPBACK,
            address=None,
            port=port,
            reason="请求了 lan，但本机没有可用的非回环地址；按关闭处理（不猜地址）",
        )
    origin = f"（{ENV_ADDRESS} 指定）" if pinned else "（本机当前活动网卡）"
    return DirectBind(
        requested=requested,
        mode=BIND_LAN,
        address=address,
        port=port,
        reason=(
            f"已开启：只在 {address}:{port} 上发布一条路由 {DIRECT_BODY_ROUTE}{origin}；"
            "仍过设备门（多锚 + 本机名册），正文不落盘、不进日志"
        ),
    )


def _task_for_device(manager: Any, item: InboxItem, task_id: str, device_id: str) -> Optional[TaskRecord]:
    task = manager.tasks.get(task_id)
    if (
        task is None
        or task.source not in ("", TASK_SOURCE_MOBILE)
        or task.device_id != device_id
        or manager.tasks.is_assistant(task_id)
        or task.state not in TERMINAL_STATES
        or item.kind != KIND_NOTIFICATION
        or item.session_id != (task.session_id or task_session_id(task_id))
        or item.data.get("task_id") != task_id
        or item.data.get("device_id") != device_id
        or item.data.get("state") != task.state
    ):
        return None
    return task


def _completed_task_judgment(task: TaskRecord) -> Optional[dict[str, Any]]:
    """Return coordinates from this execution, without looking at the current workspace."""
    if (task.state != STATE_ANSWERED or task.answered_via != "task"
            or task.attempts < 1 or not task.result_text.strip()):
        return None
    if has_mobile_judgment_authorization(task):
        return _completed_authorized_judgment(task)
    snapshot = task.workspace_judgment
    if (not snapshot or snapshot.get("session_id") != task.session_id
            or not snapshot.get("asset_id") or not snapshot.get("version")):
        return None
    if not _within_task_run(task, snapshot.get("captured_at", "")):
        return None
    return {
        "mode": MODE_WORKSPACE_ACTIVE,
        "asset_id": snapshot["asset_id"],
        "asset_version": snapshot["version"],
        **({"file_sha256": snapshot["file_sha256"]} if snapshot.get("file_sha256") else {}),
        "items": snapshot.get("adopted") or [],
    }


def _within_task_run(task: TaskRecord, timestamp: str) -> bool:
    try:
        started = datetime.fromisoformat(task.started_at)
        captured = datetime.fromisoformat(timestamp)
        finished = datetime.fromisoformat(task.finished_at)
        return captured.tzinfo is not None and started <= captured <= finished
    except (TypeError, ValueError):
        return False


def _completed_authorized_judgment(task: TaskRecord) -> Optional[dict[str, Any]]:
    binding = task.judgment_binding
    if task.attempts != 1 or not binding:
        return None
    try:
        validate_binding(binding)
    except (TypeError, ValueError):
        return None
    if binding["mode"] != MODE_SELECTED or len(binding["attempts"]) != 1:
        return None
    attempt, = binding["attempts"]
    selection, hashes = binding["selection"], binding["hashes"]
    file_sha256 = binding["asset"]["asset_sha256"]
    if (not isinstance(file_sha256, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", file_sha256)
            or file_sha256 != binding["protected_authorization"]["protected_asset_sha256"]
            or not attempt.get("judgment_item")
            or attempt.get("mode") != MODE_SELECTED or attempt.get("session_id") != task.session_id
            or attempt.get("n") != 1 or not _within_task_run(task, attempt.get("at", ""))
            or not isinstance(attempt.get("read"), dict) or attempt["read"].get("channel") != "protected"
            or attempt["read"].get("status") != "ready" or attempt["read"].get("asset_sha256") != file_sha256
            or any(attempt.get(key) != hashes[key] for key in ("bytes", "content_sha256", "prepared_block_sha256"))):
        return None
    # Existing companion versions recognize this mode as a desktop-origin judgment.
    # The additional scope distinguishes this receipt from a default workspace activation.
    return {
        "mode": MODE_WORKSPACE_ACTIVE,
        "authorization_scope": "task",
        "asset_id": selection["asset_id"],
        "asset_version": selection["asset_version"],
        "file_sha256": file_sha256.removeprefix("sha256:"),
        "items": [attempt["judgment_item"]],
    }


_JUDGMENT_MARKER = re.compile(r"(?<![\\\[])\[(judgment:[a-zA-Z0-9][a-zA-Z0-9._:-]{1,127})\](?![\[\](])")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _paragraph_citations(markdown: str, judgment: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Locate explicit citations to judgments recorded for this run."""
    if not judgment:
        return []
    known = {item.get("judgment_id") for item in judgment["items"]}
    found: list[dict[str, Any]] = []
    paragraph: list[str] = []
    fence = ""
    for number, line in enumerate([*markdown.splitlines(), ""], start=1):
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if line.strip() and not marker and not line.startswith(("    ", "\t")):
            paragraph.append(line)
            continue
        if paragraph:
            prose = re.sub(r"(`+)(?!`)(.*?)\1(?!`)", "", "\n".join(paragraph), flags=re.S)
            ids = list(dict.fromkeys(jid for jid in _JUDGMENT_MARKER.findall(prose) if jid in known))
            if ids:
                found.append({"start_line": number - len(paragraph), "end_line": number - 1,
                              "judgment_ids": ids})
            paragraph.clear()
        if marker:
            fence = marker[1]
    return found


def _completed_markdown_delivery(
    manager: Any, task: TaskRecord, judgment: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if (task.state != STATE_ANSWERED or task.answered_via != "task"
            or not task.attempts or task.file_operation_denied):
        return None
    try:
        start, finish = map(datetime.fromisoformat, (task.started_at, task.finished_at))
        paths = _declarations(task.result_text)
    except (DeliveryError, TypeError, ValueError):
        return None
    if start.tzinfo is None or finish.tzinfo is None or start > finish or len(paths) != 1:
        return None
    path = PurePosixPath(paths[0])
    if path.is_absolute() or ".." in path.parts or path.suffix.lower() != ".md":
        return None
    try:
        artifact = manager.checked_task_artifact(
            task.session_id, path.as_posix(), dispatch_write_window=(start.timestamp(), finish.timestamp()),
        )
        if not artifact.get("ok"):
            return None
        markdown = artifact["bytes"].decode("utf-8")
    except (OSError, UnicodeError):
        return None
    return {"name": path.name, "sha256": artifact["sha256"], "markdown": markdown,
            "citations": _paragraph_citations(markdown, judgment)}


def serve_item_body(
    manager: Any, item_id: str, authorization: str, *, include_judgment: bool = False,
    include_delivery: bool = False,
) -> JSONResponse:
    """The body route's single implementation, shared by the loopback app and the LAN listener.

    Refusals reuse vocabulary that already exists — nothing is invented for the LAN listener:
    ``invalid_token`` (no bearer, or a token this desktop does not accept), the device gate's own
    words (``unknown_device`` / ``device_revoked`` / ``untrusted_device_token``), and
    ``unknown_item``. The gate is re-run per request, so a device revoked a second ago loses the
    channel on its very next attempt — on either listener.

    A dispatched task's result is readable by its originating device. On explicit request, a
    completed run may also supply coordinates of its recorded judgment context. Those coordinates
    never enter the relay or the body-read audit.
    """
    scheme, _, presented = (authorization or "").partition(" ")
    token = presented.strip()
    if scheme.lower() != "bearer" or not token:
        manager._record_inbox_audit(
            action="body", via="mobile", item_id=item_id, result="invalid_token",
            reason="缺少设备令牌",
        )
        return JSONResponse(
            {"ok": False, "code": "invalid_token", "error": "需要设备令牌"},
            status_code=401,
        )
    try:
        # The same gate the frame path uses: issuer signature + this registry's own roster,
        # re-read per request. A revoked or unknown device is refused by its own name.
        device = manager.devices.verify_access(token)
    except DeviceAuthError as exc:
        manager._record_inbox_audit(
            action="body", via="mobile", item_id=item_id, result=exc.code,
            reason=exc.reason,
        )
        return JSONResponse(
            {"ok": False, "code": exc.code, "error": exc.reason}, status_code=401
        )
    refusal = manager.authorize_companion_account(device)
    if refusal:
        manager._record_inbox_audit(action="body", via="mobile", item_id=item_id,
                                    device_id=device.device_id, result=refusal)
        return JSONResponse({"ok": False, "code": refusal}, status_code=403, headers={"Cache-Control": "no-store"})
    item = manager.inbox.get(item_id)
    if item is not None and item.data.get("companion_write_approval") is True:
        # These cards have a dedicated sealed device projection. The Inbox body is desktop-only.
        item = None
    task = None
    access = getattr(manager, "assistant_access", None)
    if item is not None and access is not None and access.binding(item.session_id):
        try:
            manager.assistant_runtime.delivery_check(item.id, device.device_id)
        except Exception:
            return JSONResponse({"ok": False, "error": "assistant_remote_delivery_not_enabled"}, status_code=403)
    elif item is not None and (task_id := task_id_from_item_id(item.id)):
        # The notification is addressed to the dispatching device on both transports.
        task = _task_for_device(manager, item, task_id, device.device_id)
        if task is None:
            item = None
    if item is None:
        manager._record_inbox_audit(
            action="body", via="mobile", item_id=item_id, device_id=device.device_id,
            result="unknown_item", reason="本机没有这个条目",
        )
        return JSONResponse(
            {"ok": False, "code": "unknown_item", "error": "本机没有这个条目"},
            status_code=404,
        )
    # Metadata only — never the body itself, not even a preview or a length.
    manager._record_inbox_audit(
        action="body", via="mobile", item_id=item_id, device_id=device.device_id,
        result="served",
    )
    payload = {
        "ok": True,
        "item_id": item.id,
        "revision": int(item.revision or 1),
        "body": item.body,
        "source": "desktop",
    }
    if task is not None and (include_judgment or include_delivery):
        judgment = _completed_task_judgment(task)
        if judgment is not None:
            payload["judgment"] = judgment
        if include_delivery and (delivery := _completed_markdown_delivery(manager, task, judgment)) is not None:
            payload["delivery"] = delivery
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


def attach_direct_body_route(app: FastAPI, manager: Any) -> None:
    """Register the bare body route on ``app`` (the GUI sidecar's own, non-versioned exception)."""

    @app.get(DIRECT_BODY_ROUTE)
    def mobile_item_body(item_id: str, request: Request) -> JSONResponse:
        """One item's body, for one active paired device. Metadata-only audit, no-store response."""
        return serve_item_body(
            manager, item_id, request.headers.get("authorization", ""),
            include_judgment=request.query_params.get("include_judgment") == "1",
            include_delivery=request.query_params.get("include_delivery") == "1",
        )


def create_direct_body_app(manager: Any) -> FastAPI:
    """The narrow app the LAN listener serves: exactly one route, and no control plane at all.

    Deliberately *not* :func:`coworker.server.app.create_app`. There is no sidecar-token gate here (a
    phone does not hold that token) and no CORS middleware, so a browser page cannot read a
    cross-origin response from this listener even if a device token leaked into it. Interactive docs
    are off too — the surface is one route and it should be discoverable only from this file.
    """
    app = FastAPI(
        title="coworker-direct-body",
        version="0.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    attach_direct_body_route(app, manager)
    return app


def _bound_port(server: Any, fallback: int) -> int:
    """The port uvicorn actually bound, read back from the listening socket it opened."""
    for served in getattr(server, "servers", None) or []:
        for sock in getattr(served, "sockets", None) or []:
            try:
                return int(sock.getsockname()[1])
            except OSError:
                continue
    return fallback


class LanBodyListener:
    """A running narrow listener. ``stop()`` is idempotent and never raises."""

    def __init__(self, server: Any, thread: threading.Thread, address: str, port: int) -> None:
        self._server = server
        self._thread = thread
        self.address = address
        self.port = port

    @property
    def base_url(self) -> str:
        """Exactly the value the phone types into ``direct.base_url``."""
        return f"http://{self.address}:{self.port}"

    def stop(self, timeout: float = 5.0) -> None:
        try:
            self._server.should_exit = True
        except Exception:  # noqa: BLE001 — shutdown must never raise into the caller's finally
            pass
        if self._thread.is_alive():
            self._thread.join(timeout)


def start_direct_lan_listener(
    manager: Any,
    *,
    bind: Optional[DirectBind] = None,
    log: Optional[Any] = None,
) -> Optional[LanBodyListener]:
    """Start the narrow LAN listener, or return ``None`` and say why.

    Returning ``None`` is the normal, default outcome: with the switch closed there is no second
    socket, no second thread, and nothing a phone could connect to.
    """
    if packaged_companion_disabled():
        return None
    if log is None:
        # Flushed on purpose: a launch decision must land in the server log even when stdout is a
        # file or a pipe (the desktop shell captures it), not wait in a block buffer.
        log = lambda line: print(line, flush=True)  # noqa: E731 — one-line default sink
    resolved = bind if bind is not None else resolve_direct_bind()
    if not resolved.enabled or not resolved.address:
        log(f"[coworker] 局域网正文通道：{resolved.reason}")
        return None

    import uvicorn

    config = uvicorn.Config(
        app=create_direct_body_app(manager),
        host=resolved.address,
        port=resolved.port,
        log_level="warning",
        # The request line carries the item id, and the body must never be in any log. Off.
        access_log=False,
    )
    server = uvicorn.Server(config)

    def _serve() -> None:
        try:
            server.run()
        except SystemExit:
            # uvicorn's STARTUP_FAILURE path (the address is taken, or is not on this machine).
            # ``server.started`` stays False and the caller reports one plain line; letting the
            # SystemExit escape would surface as an unhandled exception in a daemon thread.
            pass

    thread = threading.Thread(target=_serve, name="kdna-direct-lan", daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        try:
            server.should_exit = True
        except Exception:  # noqa: BLE001
            pass
        thread.join(5.0)
        log(
            "[coworker] 局域网正文通道开启失败："
            f"{resolved.address}:{resolved.port} 没能接受连接（端口被占？地址不在本机？）——已按关闭处理"
        )
        return None
    listener = LanBodyListener(
        server=server,
        thread=thread,
        address=resolved.address,
        port=_bound_port(server, resolved.port),
    )
    log(f"[coworker] 局域网正文通道：{resolved.reason}")
    log(f"[coworker] 手机端配 direct.base_url = {listener.base_url}")
    return listener
