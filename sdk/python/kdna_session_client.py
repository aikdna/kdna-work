"""``session-contract@1`` 的最小可用 SDK —— 桌面 / 手机 / 第三方宿主共用的薄客户端。

它**只依赖 Python 标准库**（``urllib``），因为它要能被任何宿主塞进去：桌面 webview 的侧车、
手机端的本地桥、第三方脚本。它**不 import** ``coworker`` 的任何东西——SDK 与实现之间只有契约，
没有共享内存、没有共享代码路径（这样"两条读路径读同一份权威状态"才是可验证的，而不是靠同一份
代码假装同源）。

用法（对着一个本机侧车；``token`` 只在需要时给，**永远不要把它打进日志**）::

    from kdna_session_client import ProjectSessionClient

    host = ProjectSessionClient("http://127.0.0.1:8765", viewer="j-abc-1234", host="third-party")
    session = host.create(project_id, agent_id="j-abc-1234", title="第 1 讲讲稿")["session"]

    host.send(project_id, session, "ask", to="j-abc-5678", question="封面用哪个色系？")
    host.send(project_id, session, "dispatch", to="j-abc-1234", title="第 1 讲讲稿",
              criteria=["每页只讲一个点"])

    events = host.resume(project_id, session, after=0)     # 续传：按 seq 只拿没拿过的
    host.close(project_id, session, reason="这一讲收工")

契约里没有"猜"：任何拒绝都带 ``code``（见 ``SessionRefused.code``，取值就是
``contracts/session-contract.json`` 的 ``refusals`` 表），宿主按码分支即可。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterable, Optional

#: 这一版 SDK 说的契约（与 ``contracts/session-contract.json`` 的 ``contract`` 逐字相同；
#: 门 ``scripts/check_session_contract.py`` 会核，不靠人记）。
SESSION_CONTRACT = "session-contract@1"

#: 服务端可能给出的全部具名拒绝码（SDK 按码分支，不去猜中文提示）。
REFUSAL_CODES = frozenset(
    {
        "PAYLOAD_INVALID",
        "EVENT_KIND_UNKNOWN",
        "HOST_NOT_RECOGNIZED",
        "RESUME_POINT_INVALID",
        "SESSION_NOT_AUTHORIZED",
        "SESSION_HOST_MISMATCH",
        "SESSION_NOT_FOUND",
        "PROJECT_NOT_FOUND",
        "CONTRACT_VERSION_MISMATCH",
        "SESSION_CLOSED",
        "SESSION_BINDING_MISMATCH",
        "PROJECT_ARCHIVED",
        "PROJECT_PAUSED",
        "SEQ_GAP_DETECTED",
    }
)


class SessionRefused(RuntimeError):
    """一次具名拒绝。``code`` 是机器可读的（``REFUSAL_CODES`` 里的一个），``http`` 是状态码。"""

    def __init__(self, code: str, message: str, *, http: int = 0, payload: Optional[dict] = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.http = http
        self.payload = dict(payload or {})


def session_id_of(session: Any) -> str:
    """``str`` / ``dict`` 都收：调用方可以整条会话丢进来，也可以只给 id。"""

    if isinstance(session, str):
        return session
    if isinstance(session, dict):
        if "id" in session:
            return str(session["id"])
        inner = session.get("session")
        if isinstance(inner, dict) and inner.get("id"):
            return str(inner["id"])
    raise ValueError(f"给不出会话 id: {session!r}")


class ProjectSessionClient:
    """一个宿主的会话面客户端。**它是视图**：不缓存权威状态，不自己拼 seq。"""

    def __init__(
        self,
        base_url: str,
        *,
        token: str = "",
        contract: str = SESSION_CONTRACT,
        viewer: str = "",
        host: str = "third-party",
        timeout: float = 10.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.contract = contract
        self.viewer = viewer
        self.host = host
        self.timeout = timeout

    # ── 传输 ──────────────────────────────────────────────────────────────
    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        body: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        query = {k: v for k, v in (params or {}).items() if v is not None}
        url = self.base_url + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {
            "content-type": "application/json",
            # 契约版本**每次都带上**：宿主的"我按哪一版说话"是显式声明，不是隐式默认。
            "x-kdna-session-contract": self.contract,
        }
        if self.token:
            headers["x-kdna-work-token"] = self.token
        request = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8") or "{}")
                status = int(getattr(response, "status", 200))
        except urllib.error.HTTPError as exc:  # noqa: PERF203 - 具名拒绝走这里
            raw = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw or "{}")
            except json.JSONDecodeError:
                payload = {"ok": False, "message": raw[:200]}
            status = int(exc.code)
            if isinstance(payload, dict) and payload.get("refused"):
                raise SessionRefused(
                    str(payload.get("code") or "UNKNOWN"),
                    str(payload.get("message") or ""),
                    http=status,
                    payload=payload,
                ) from exc
            raise SessionRefused(
                "HTTP_ERROR", f"{method.upper()} {path} → {status}", http=status, payload=payload
            ) from exc
        if isinstance(payload, dict) and payload.get("refused"):
            raise SessionRefused(
                str(payload.get("code") or "UNKNOWN"),
                str(payload.get("message") or ""),
                http=status,
                payload=payload,
            )
        if not isinstance(payload, dict):
            raise SessionRefused("HTTP_ERROR", f"{method.upper()} {path} → 非对象响应", http=status)
        return payload

    def _session_path(self, project_id: str, session: Optional[Any] = None, *tail: str) -> str:
        base = f"/v1/projects/{urllib.parse.quote(project_id)}/sessions"
        if session is None:
            return base
        return "/".join([base, urllib.parse.quote(session_id_of(session)), *tail])

    # ── 生命周期 ──────────────────────────────────────────────────────────
    def create(
        self,
        project_id: str,
        *,
        agent_id: str,
        title: str = "",
        by: str = "user",
        host: Optional[str] = None,
    ) -> dict[str, Any]:
        """建会话。``agent_id`` 是它绑定的那个成员（会话就是那个成员的上下文载体）。"""

        return self._request(
            "POST",
            self._session_path(project_id),
            body={
                "agent_id": agent_id,
                "viewer": self.viewer,
                "contract": self.contract,
                "host": host or self.host,
                "by": by,
                "title": title,
            },
        )

    def sessions(self, project_id: str, *, as_viewer: str = "") -> dict[str, Any]:
        return self._request(
            "GET",
            self._session_path(project_id),
            params={"viewer": as_viewer or self.viewer, "contract": self.contract},
        )

    def info(self, project_id: str, session: Any, *, as_viewer: str = "") -> dict[str, Any]:
        return self._request(
            "GET",
            self._session_path(project_id, session),
            params={"viewer": as_viewer or self.viewer, "contract": self.contract},
        )

    def send(self, project_id: str, session: Any, kind: str, **payload: Any) -> dict[str, Any]:
        """追加一条既有五类之一的事件。**说话人由服务端定**（本方法不给 ``frm`` 的口子）。"""

        return self._request(
            "POST",
            self._session_path(project_id, session, "messages"),
            body={
                "viewer": self.viewer,
                "contract": self.contract,
                "kind": kind,
                "payload": payload,
            },
        )

    # ── 订阅 / 续传 ───────────────────────────────────────────────────────
    def events(
        self,
        project_id: str,
        session: Any,
        *,
        after: Optional[int] = None,
        snapshot: bool = False,
        require_contiguous: bool = False,
        as_viewer: str = "",
    ) -> dict[str, Any]:
        """订阅：``after`` 之后的事件。``after`` 不传 = 从会话的水位起。"""

        return self._request(
            "GET",
            self._session_path(project_id, session, "events"),
            params={
                "viewer": as_viewer or self.viewer,
                "contract": self.contract,
                "after": after,
                "snapshot": "true" if snapshot else None,
                "require_contiguous": "true" if require_contiguous else None,
            },
        )

    def resume(
        self, project_id: str, session: Any, *, after: Optional[int] = None, as_viewer: str = ""
    ) -> list[dict[str, Any]]:
        """断线重连：从 ``after`` 继续拿。**缺位次就拒**，绝不把断流当成完整重放。

        两处校：①服务端 ``require_contiguous`` 那一路（有洞就具名拒）；②客户端自己按
        ``from_seq..to_seq`` 减掉"对我不显示的位次"再逐位比对——宿主不假设服务端是诚实的。
        """

        payload = self.events(
            project_id, session, after=after, require_contiguous=True, as_viewer=as_viewer
        )
        rows = list(payload.get("events") or [])
        seqs = [int(row["seq"]) for row in rows]
        omitted = {int(s) for s in payload.get("omitted") or []}
        expected = [
            n
            for n in range(int(payload["from_seq"]), int(payload["to_seq"]) + 1)
            if n not in omitted
        ]
        if seqs != expected:
            raise SessionRefused(
                "SEQ_GAP_DETECTED",
                f"续传拿到的位次 {seqs} 与应有的 {expected} 不一致——这段流不可信",
                http=409,
                payload=payload,
            )
        return rows

    def snapshot(self, project_id: str, session: Any, *, after: Optional[int] = None) -> dict[str, Any]:
        """要快照：当前状态读数（任务 / 复查 / 产物）。**它不编造缺失的事件。**"""

        payload = self.events(project_id, session, after=after, snapshot=True)
        if payload.get("mode") != "snapshot" or not payload.get("snapshot"):
            raise SessionRefused("PAYLOAD_INVALID", "服务端没有给出快照（mode != snapshot）", payload=payload)
        return payload["snapshot"]

    # ── 收尾 ──────────────────────────────────────────────────────────────
    def close(self, project_id: str, session: Any, *, reason: str = "") -> dict[str, Any]:
        return self._request(
            "POST",
            self._session_path(project_id, session, "close"),
            body={"viewer": self.viewer, "contract": self.contract, "reason": reason},
        )

    def archive(self, project_id: str, session: Any) -> dict[str, Any]:
        return self._request(
            "POST",
            self._session_path(project_id, session, "archive"),
            body={"viewer": self.viewer, "contract": self.contract},
        )

    # ── 方便宿主的小工具 ──────────────────────────────────────────────────
    def tail(
        self, project_id: str, session: Any, *, after: Optional[int] = None
    ) -> tuple[list[dict[str, Any]], int]:
        """``(新事件, 新游标)`` —— 宿主把它存起来，下次断线就从游标续。"""

        payload = self.events(project_id, session, after=after)
        rows: Iterable[dict[str, Any]] = payload.get("events") or []
        return list(rows), int(payload.get("to_seq") or 0)
