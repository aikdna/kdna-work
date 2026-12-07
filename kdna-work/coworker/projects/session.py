"""B6 / 17o —— **会话契约** ``session-contract@1`` 的服务端实现。

这一层要回答的问题只有一个：**会话怎么成为服务端的一等公民**，而不是"桌面客户端自己记着"。

三条不可动摇的口径（设计稿 §9.4 / §9.6 / 本单）：

1. **"会话"不是用户可见对象。** 用户可见的只有 **员工 / 项目 / 任务 / 产物**；会话是"某个
   Agent 在某个项目里的上下文载体"，退到实现层。所以本模块**不新增事件类型**（复用 B4 的
   ``ask`` / ``answer`` / ``dispatch`` / ``report`` / ``review`` 五类一等事件），也**不往用户
   看得到的消息流里写"会话已创建"这种实现细节**——会话的生命周期记在会话注册表里。
2. **权威状态在服务端。** 事件的权威在 ``ProjectStore``（项目文件），会话的身份 / 绑定 /
   水位 / 生命周期在 ``ProjectSessionStore``（会话注册表）。客户端只是视图：它**不能声明自己
   是谁**（说话人由服务端按会话绑定注入）、**不能声明契约版本**（只说它要哪一版，不匹配就具名
   拒绝）、**不能自己拼状态**（续传只有"重放"和"快照"两种明确形态）。
3. **不削弱桌面。** 这个模块**只读** B4 的可见性判定（:meth:`ProjectService._message_scope`）
   与权威事件流（``project.messages``），**没有第二份状态、没有第二套"谁能看"**；桌面走
   ``GET /v1/projects/{id}/messages``，多宿主走会话面，两条读路径读的是**同一个文件**。

断线 / 重连的边界（本单第 1 条第 3 点，逐条可测）：

- **重放**（``mode="replay"``）：窗口 ``(after, head]`` 里**权威流连续**时，逐条给事件。
- **快照**（``mode="snapshot"``）：窗口里有洞（位次缺号）时**不给"看起来像重放"的东西**，
  改给当前状态读数（任务生命周期 / 复查记录 / 产物清单）+ ``replay_unavailable_reason``。
- ``after`` 超出 ``[0, head]`` → 具名拒绝 ``RESUME_POINT_INVALID``；要求连续却拿到洞 →
  具名拒绝 ``SEQ_GAP_DETECTED``（客户端要么改请求快照，要么承认这段流不可信）。

契约的机检副本在 ``contracts/session-contract.json``，门在 ``scripts/check_session_contract.py``
（``make lint`` 会调它）——**改这里必须同时改那两处**，否则门红。
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

from .models import (
    CreatedBy,
    MessageEvent,
    MessageKind,
    Project,
    ProjectError,
    ProjectStatus,
    ViewerRole,
)
from .service import ProjectService
from .store import _atomic_write

#: 契约名（唯一）。客户端逐字声明它，服务端逐字比对——**不匹配就具名拒绝，不静默降级**。
SESSION_CONTRACT = "session-contract@1"
#: 契约版本号（与契约文档/JSON 里的 ``version`` 必须相等，门会核）。
SESSION_CONTRACT_VERSION = 1
#: 会话 id 形如 ``s<12 hex>``：不可变、不复用、不出现在用户可见文案里。
SESSION_ID_RE = re.compile(r"^s[0-9a-f]{12}$")
#: 生命周期：``open`` → ``closed``（不再追加）→ ``archived``（留档，终态）。
SESSION_STATES = ("open", "closed", "archived")
#: 声明宿主类型。第三方宿主必须声明自己是什么，服务端不认识就拒（不是"默认放行"）。
SESSION_HOST_KINDS = ("desktop", "mobile", "third-party")
#: 会话注册表落盘目录名（与桌面会话的 ``conversations`` / ``coworker.db`` 分开，互不覆盖）。
SESSIONS_DIRNAME = "project-sessions"

#: 具名拒绝码 → HTTP 状态。**每一个都是"拒"，不是"空对象"**：新接口不许因为"是新接口"而放行。
REFUSAL_HTTP: dict[str, int] = {
    "PAYLOAD_INVALID": 400,
    "EVENT_KIND_UNKNOWN": 400,
    "HOST_NOT_RECOGNIZED": 400,
    "RESUME_POINT_INVALID": 400,
    "SESSION_NOT_AUTHORIZED": 403,
    "SESSION_HOST_MISMATCH": 403,
    "SESSION_NOT_FOUND": 404,
    "PROJECT_NOT_FOUND": 404,
    "CONTRACT_VERSION_MISMATCH": 409,
    "SESSION_CLOSED": 409,
    "SESSION_BINDING_MISMATCH": 409,
    "PROJECT_ARCHIVED": 409,
    # **暂停**（W25/W24 · 第 45 回合）：与归档同为"不再接受会话动作"，但 **code 分开**
    # ——客户端按键名分流时不会把"暂停"误当成"归档"。
    "PROJECT_PAUSED": 409,
    "SEQ_GAP_DETECTED": 409,
}


def new_session_id() -> str:
    return f"s{uuid.uuid4().hex[:12]}"


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


class SessionRefusal(ProjectError):
    """一次**具名拒绝**：带机器可读的 ``code`` + 说明 + 该用哪个 HTTP 状态。

    ``ProjectError`` 的子类，所以既有的"模型层出错"处理不会被绕过；多出来的是 ``code`` ——
    宿主（桌面 / 手机 / 第三方）可以**按码分支**，而不是去猜一句中文提示。
    """

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        if code not in REFUSAL_HTTP:
            raise ValueError(f"未登记的拒绝码: {code!r}（先登记再拒，别造临时码）")
        super().__init__(message)
        self.code = code
        self.http_status = REFUSAL_HTTP[code]
        self.extra = dict(extra)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "refused": True,
            "code": self.code,
            "message": str(self),
            "contract": SESSION_CONTRACT,
            "http": self.http_status,
            **self.extra,
        }


@dataclass
class ProjectSession:
    """一个会话的**身份 + 绑定 + 水位 + 生命周期**。

    ``project_id`` / ``agent_id`` / ``contract`` / ``host`` / ``created_seq`` 是**不可变绑定**：
    服务端在任何写入路径上都会拿 :meth:`binding` 逐字比对（:meth:`ProjectSessionStore.update`），
    改了就是 ``SESSION_BINDING_MISMATCH``——"换个人接着用这个会话"不是合法操作。
    """

    id: str
    project_id: str
    agent_id: str
    contract: str = SESSION_CONTRACT
    host: str = "desktop"
    state: str = "open"
    created_by: str = CreatedBy.USER.value
    #: 会话开启时权威事件流的水位。客户端不传 ``after`` 时从这里续。
    created_seq: int = 0
    title: str = ""
    created_at: float = field(default_factory=time.time)
    closed_at: Optional[float] = None
    archived_at: Optional[float] = None
    close_reason: str = ""

    def __post_init__(self) -> None:
        if not SESSION_ID_RE.match(self.id or ""):
            raise ProjectError(f"会话 id 不合法: {self.id!r}（须形如 s<12 hex>）")
        if not self.project_id:
            raise ProjectError("会话必须绑定一个项目")
        if not self.agent_id:
            raise ProjectError("会话必须绑定一个成员（它就是那个成员的上下文载体）")
        if self.contract != SESSION_CONTRACT:
            raise ProjectError(
                f"会话契约逐字冻结为 {SESSION_CONTRACT}，不接受 {self.contract!r}"
            )
        if self.host not in SESSION_HOST_KINDS:
            raise ProjectError(f"未知宿主类型: {self.host!r}")
        if self.state not in SESSION_STATES:
            raise ProjectError(f"未知会话状态: {self.state!r}")
        if self.created_by not in {c.value for c in CreatedBy}:
            raise ProjectError(f"未知 created_by: {self.created_by!r}")
        if self.created_seq < 0:
            raise ProjectError("created_seq 不能是负数")

    def binding(self) -> tuple[str, str, str, str, str, int]:
        return (
            self.id,
            self.project_id,
            self.agent_id,
            self.contract,
            self.host,
            int(self.created_seq),
        )

    def to_dict(self) -> dict[str, Any]:
        return _plain(dict(self.__dict__))

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ProjectSession":
        names = set(cls.__dataclass_fields__)  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in (raw or {}).items() if k in names})


class ProjectSessionStore:
    """会话注册表：``<state>/project-sessions/sessions.json``。

    **一个文件、原子写、0600**（沿用 ``ProjectStore`` 的先例：状态是可检视的，不是黑盒）。
    它**不拥有**事件流——事件仍然只有一份，在 ``ProjectStore`` 的项目文件里。
    """

    def __init__(self, root: Optional[str | Path] = None) -> None:
        if root is None:
            from ..secrets import state_dir

            root = state_dir() / SESSIONS_DIRNAME
        self.root = Path(root)
        self.path = self.root / "sessions.json"
        self._lock = threading.RLock()

    # -- 读 ---------------------------------------------------------------
    def load(self) -> list[ProjectSession]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return []
        rows = raw.get("sessions") if isinstance(raw, dict) else None
        records: list[ProjectSession] = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            try:
                records.append(ProjectSession.from_dict(row))
            except ProjectError:
                continue  # 坏行不拖垮整张表（与 ProjectStore.list 同一个原则）
        return records

    def get(self, session_id: str) -> ProjectSession:
        for record in self.load():
            if record.id == session_id:
                return record
        raise SessionRefusal(
            "SESSION_NOT_FOUND",
            f"会话不存在: {session_id!r}（服务端没有任何一条会话是这个 id；"
            "这不是空对象，是一个具名错误）",
            session_id=session_id,
        )

    def list_for(self, project_id: str) -> list[ProjectSession]:
        return [r for r in self.load() if r.project_id == project_id]

    # -- 写 ---------------------------------------------------------------
    def add(self, record: ProjectSession) -> ProjectSession:
        with self._lock:
            records = self.load()
            if any(r.id == record.id for r in records):
                raise SessionRefusal("SESSION_BINDING_MISMATCH", f"会话 id 已被占用: {record.id}")
            records.append(record)
            self._write(records)
            return record

    def update(self, record: ProjectSession) -> ProjectSession:
        """只允许改**生命周期**字段；绑定字段（:meth:`ProjectSession.binding`）必须逐字不变。"""

        with self._lock:
            records = self.load()
            for index, existing in enumerate(records):
                if existing.id != record.id:
                    continue
                if existing.binding() != record.binding():
                    raise SessionRefusal(
                        "SESSION_BINDING_MISMATCH",
                        f"会话 {record.id} 的绑定被改动（{existing.binding()} → "
                        f"{record.binding()}）——身份不可变，要换人就开新会话",
                    )
                records[index] = record
                self._write(records)
                return record
            raise SessionRefusal("SESSION_NOT_FOUND", f"会话不存在: {record.id!r}")

    def delete_for(self, project_id: str) -> int:
        """移除指定项目的全部会话契约注册记录；不影响工作目录文件。"""
        with self._lock:
            records = self.load()
            kept = [r for r in records if r.project_id != project_id]
            removed = len(records) - len(kept)
            if removed:
                self._write(kept)
            return removed

    def _write(self, records: Sequence[ProjectSession]) -> None:
        payload = {
            "contract": SESSION_CONTRACT,
            "version": SESSION_CONTRACT_VERSION,
            "sessions": [r.to_dict() for r in records],
        }
        _atomic_write(
            self.path, json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False)
        )


def _seq_gaps(lower: int, head: int, present: set[int]) -> list[int]:
    """窗口 ``(lower, head]`` 里**权威流缺掉的位次**（跳号 = 有一次写丢了）。

    这是"重放"能不能成立的分水岭：有洞就不是重放。判定只此一处，负向对照直接打这一行。
    """

    return [n for n in range(lower + 1, head + 1) if n not in present]


def _event_row(project: Project, message: MessageEvent, *, scope: str, session_id: str) -> dict[str, Any]:
    return {
        "seq": message.seq,
        "id": message.id,
        "session_id": session_id,
        "project_id": project.id,
        "kind": message.kind,
        "frm": message.frm,
        "to": message.to,
        "visibility": message.visibility,
        "body": message.body,
        "refs": dict(message.refs or {}),
        "at": message.at,
        "scope": scope,
    }


class ProjectSessionService:
    """会话契约的服务端面。构造时注入 B1 的项目服务（**不复制**它的状态）。"""

    def __init__(
        self,
        projects: ProjectService,
        store: Optional[ProjectSessionStore] = None,
    ) -> None:
        self.projects = projects
        self.store = store or ProjectSessionStore()

    # ── 契约版本协商（本单第 1 条第 4 点） ─────────────────────────────────
    @staticmethod
    def negotiate(contract: str) -> str:
        """客户端声明契约版本；不匹配 → **具名拒绝**（不是静默降级到旧语义）。

        为什么必须拒："静默降级"会让新宿主的请求被旧语义解释，而那正是**最难查的一类线上
        分歧**（客户端以为自己拿到了 v2 的断线语义，服务端其实按 v1 发的）。
        """

        received = (contract or "").strip()
        if received != SESSION_CONTRACT:
            raise SessionRefusal(
                "CONTRACT_VERSION_MISMATCH",
                f"客户端声明的契约是 {received or '（空）'}，本服务端只提供 {SESSION_CONTRACT}"
                "——拒绝协商，不静默降级（要么客户端改用这一版，要么服务端升到客户端那一版）",
                received=received,
                supported=[SESSION_CONTRACT],
            )
        return received

    @staticmethod
    def _require_host(host: str) -> str:
        value = (host or "").strip()
        if value not in SESSION_HOST_KINDS:
            raise SessionRefusal(
                "HOST_NOT_RECOGNIZED",
                f"宿主类型 {value or '（空）'} 不认识；契约里只有 {list(SESSION_HOST_KINDS)}",
                received=value,
                supported=list(SESSION_HOST_KINDS),
            )
        return value

    # ── 基础读取与鉴权 ────────────────────────────────────────────────────
    def _project(self, project_id: str) -> Project:
        try:
            return self.projects.store.get(project_id)
        except ProjectError as exc:
            raise SessionRefusal(
                "PROJECT_NOT_FOUND", f"项目不存在: {project_id!r}（{exc}）", project_id=project_id
            ) from exc

    @staticmethod
    def _require_project_open(project: Project) -> None:
        if project.assistant_origin is not None:
            raise SessionRefusal("SESSION_NOT_AUTHORIZED", "assistant_project_execution_not_enabled")
        if project.status != ProjectStatus.ACTIVE.value:
            # **W24 第 1 步顺手修（第 45 回合）**：**按状态分派 code 与人话**——
            # 暂停 ⇒ `PROJECT_PAUSED`／「已暂停」；归档 ⇒ `PROJECT_ARCHIVED`／「已归档」。
            # （此前一律报 `PROJECT_ARCHIVED` ＋「项目已归档（paused）」——**code 与话都不准**。）
            paused = project.status == ProjectStatus.PAUSED.value
            raise SessionRefusal(
                "PROJECT_PAUSED" if paused else "PROJECT_ARCHIVED",
                f"项目{'已暂停' if paused else '已归档'}（{project.status}）"
                f"——{'暂停' if paused else '归档'}的项目不再接受会话动作",
                project_id=project.id,
            )

    def _role(self, project: Project, viewer: str) -> str:
        """视角判定**复用 B4 的那一份**（``ProjectService._viewer_role``）——不另写一套。"""

        return ProjectService._viewer_role(project, viewer)  # noqa: SLF001 - 同一份判定

    def _require_insider(self, project: Project, viewer: str, *, what: str) -> str:
        role = self._role(project, viewer)
        if role == ViewerRole.OUTSIDER.value:
            raise SessionRefusal(
                "SESSION_NOT_AUTHORIZED",
                f"{viewer!r} 既不是项目 {project.id} 的成员，也不是这个项目的用户视角"
                f"——{what}被拒（越权不因为「这是新接口」而放行）",
                project_id=project.id,
                viewer=viewer,
            )
        return role

    def _bound_session(self, project_id: str, session_id: str) -> ProjectSession:
        record = self.store.get(session_id)
        if record.project_id != project_id:
            raise SessionRefusal(
                "SESSION_NOT_FOUND",
                f"会话 {session_id!r} 不属于项目 {project_id!r}（它绑在 {record.project_id}）"
                "——具名错误，不是一个空对象",
                session_id=session_id,
                project_id=project_id,
            )
        return record

    # ── 创建（生命周期第 1 步） ───────────────────────────────────────────
    def create(
        self,
        project_id: str,
        *,
        agent_id: str,
        viewer: str,
        contract: str,
        host: str = "desktop",
        by: str = CreatedBy.USER.value,
        title: str = "",
    ) -> dict[str, Any]:
        """给一个**在岗成员**开一个会话（= 它的上下文载体）。

        谁能开（都走同一份视角判定）：**用户**（给任何成员开）、**项目负责人**（给成员开）、
        **成员自己**（开自己的）。别的成员不能替别人开——否则"谁的上下文"就说不清了。
        """

        self.negotiate(contract)
        host = self._require_host(host)
        if by not in {c.value for c in CreatedBy}:
            raise SessionRefusal("PAYLOAD_INVALID", f"未知 created_by: {by!r}", received=by)
        project = self._project(project_id)
        self._require_project_open(project)
        role = self._require_insider(project, viewer, what="开会话")
        agent = project.agent(agent_id)
        if agent is None or agent.archived:
            raise SessionRefusal(
                "PAYLOAD_INVALID",
                f"成员不存在或已归档: {agent_id!r}（会话必须绑在岗成员上）",
                agent_id=agent_id,
            )
        if role == ViewerRole.MEMBER.value and viewer != agent_id:
            raise SessionRefusal(
                "SESSION_NOT_AUTHORIZED",
                f"成员 {viewer!r} 不能替 {agent_id!r} 开上下文——每个人只开自己的",
                viewer=viewer,
                agent_id=agent_id,
            )
        record = ProjectSession(
            id=new_session_id(),
            project_id=project.id,
            agent_id=agent.id,
            contract=SESSION_CONTRACT,
            host=host,
            created_by=by,
            created_seq=int(project.seq),
            title=str(title or ""),
        )
        self.store.add(record)
        return {
            "ok": True,
            "readonly": False,
            "contract": SESSION_CONTRACT,
            "session": record.to_dict(),
            "binding": {
                "project_id": record.project_id,
                "agent_id": record.agent_id,
                "host": record.host,
                "contract": record.contract,
                "created_seq": record.created_seq,
            },
            "head_seq": int(project.seq),
            "lifecycle": list(SESSION_STATES),
        }

    # ── 追加消息（生命周期第 2 步） ───────────────────────────────────────
    def append(
        self,
        project_id: str,
        session_id: str,
        *,
        viewer: str,
        contract: str,
        kind: str,
        payload: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """往会话里追加一条**既有五类之一**的事件——**说话人由服务端按会话绑定注入**。

        客户端**不能声明** ``frm``：载荷里出现什么都以会话绑定的那个成员为准。这一条让
        "宿主只是视图"变成结构事实，而不是约定。
        """

        self.negotiate(contract)
        record = self._bound_session(project_id, session_id)
        project = self._project(project_id)
        self._require_insider(project, viewer, what="追加消息")
        if viewer != record.agent_id:
            raise SessionRefusal(
                "SESSION_HOST_MISMATCH",
                f"会话 {session_id} 绑在成员 {record.agent_id!r} 上，"
                f"{viewer!r} 不能用它发言——替别人说话不是「视图」，是越权",
                session_id=session_id,
                bound_agent=record.agent_id,
                viewer=viewer,
            )
        if record.state != "open":
            raise SessionRefusal(
                "SESSION_CLOSED",
                f"会话 {session_id} 已 {'关闭' if record.state == 'closed' else '归档'}"
                f"（{record.state}）——不再接受追加；要接着干就开新会话",
                session_id=session_id,
                state=record.state,
            )
        self._require_project_open(project)
        kind_value = str(kind or "")
        if kind_value not in {k.value for k in MessageKind}:
            raise SessionRefusal(
                "EVENT_KIND_UNKNOWN",
                f"未知事件类型 {kind_value or '（空）'}——会话契约只有 B4 的五类一等事件，"
                "不另造一套",
                received=kind_value,
                supported=[k.value for k in MessageKind],
            )
        body = dict(payload or {})
        frm = record.agent_id
        service = self.projects
        try:
            if kind_value == MessageKind.ASK.value:
                self._need(body, ("to", "question"))
                service.ask(
                    project.id, frm=frm, to=str(body["to"]), question=str(body["question"]),
                    refs=body.get("refs"),
                    visibility=str(body.get("visibility", "process")),
                )
            elif kind_value == MessageKind.ANSWER.value:
                self._need(body, ("to_ask", "answer"))
                service.answer(
                    project.id, frm=frm, to=str(body.get("to", "")), to_ask=str(body["to_ask"]),
                    answer=str(body["answer"]), refs=body.get("refs"),
                )
            elif kind_value == MessageKind.DISPATCH.value:
                self._need(body, ("to", "title"))
                service.dispatch(
                    project.id, frm=frm, to=str(body["to"]), title=str(body["title"]),
                    instructions=str(body.get("instructions", "")),
                    criteria=body.get("criteria") or (),
                    criteria_refs=body.get("criteria_refs") or (),
                )
            elif kind_value == MessageKind.REPORT.value:
                self._need(body, ("task_id", "summary"))
                service.report(
                    project.id, str(body["task_id"]), agent_id=frm,
                    summary=str(body["summary"]), detail=str(body.get("detail", "")),
                    artifacts=body.get("artifacts") or (),
                    evidence=body.get("evidence"),
                )
            else:  # review
                self._need(body, ("task_id", "verdict"))
                service.review(
                    project.id, str(body["task_id"]), reviewer=frm,
                    verdict=str(body["verdict"]), reason=str(body.get("reason", "")),
                )
        except ProjectError as exc:
            # 写面的闸门（可见性之外的那几道：任务状态 / 越权 / 判据 / 自审…）**原样保留**：
            # 新面不是绕过旧闸门的通道，只是同一批写面的另一个入口。
            raise SessionRefusal("PAYLOAD_INVALID", f"追加被写面拒绝：{exc}") from exc

        fresh = self._project(project.id)
        newest = max(fresh.messages, key=lambda m: m.seq)
        scope = ProjectService._message_scope(  # noqa: SLF001 - 同一份可见性判定
            fresh, newest, viewer, self._role(fresh, viewer)
        )
        return {
            "ok": True,
            "readonly": False,
            "contract": SESSION_CONTRACT,
            "session": record.to_dict(),
            "event": _event_row(fresh, newest, scope=scope, session_id=record.id),
            "head_seq": int(fresh.seq),
        }

    @staticmethod
    def _need(payload: dict[str, Any], required: Sequence[str]) -> None:
        missing = [name for name in required if payload.get(name) in (None, "")]
        if missing:
            raise SessionRefusal(
                "PAYLOAD_INVALID",
                f"这条事件缺必需字段 {missing}（契约里每个类型都有必填项）",
                missing=missing,
            )

    # ── 订阅 / 续传（生命周期第 3 步） ───────────────────────────────────
    def events(
        self,
        project_id: str,
        session_id: str,
        *,
        viewer: str,
        contract: str,
        after: Optional[int] = None,
        snapshot: bool = False,
        require_contiguous: bool = False,
    ) -> dict[str, Any]:
        """从 ``after`` 之后续传：**能重放就给重放，不能重放就给快照**（两种形态都具名）。"""

        self.negotiate(contract)
        record = self._bound_session(project_id, session_id)
        project = self._project(project_id)
        role = self._require_insider(project, viewer, what="订阅会话事件")

        head = int(project.seq)
        lower = record.created_seq if after is None else int(after)
        if lower < 0 or lower > head:
            raise SessionRefusal(
                "RESUME_POINT_INVALID",
                f"续传点 after={lower} 不在 [0, {head}] 里——服务端不会把无效起点当成 0 处理",
                after=lower,
                head_seq=head,
            )

        present = {m.seq for m in project.messages}
        gaps = _seq_gaps(lower, head, present)
        contiguous = not gaps

        if gaps and require_contiguous:
            raise SessionRefusal(
                "SEQ_GAP_DETECTED",
                f"窗口 ({lower}, {head}] 里权威事件流缺位次 {gaps}——这段流不是连续的重放，"
                "要么改请求快照，要么先修数据",
                gaps=gaps,
                after=lower,
                head_seq=head,
            )

        common = {
            "ok": True,
            "readonly": True,
            "refused": False,
            "contract": SESSION_CONTRACT,
            "session": record.to_dict(),
            "project": project.id,
            "viewer": viewer,
            "role": role,
            "after": lower,
            "from_seq": lower + 1,
            "to_seq": head,
            "head_seq": head,
            "seq_contiguous": contiguous,
            "gaps": gaps,
        }
        # **重放 / 快照的边界**：有洞就不给"看起来像重放"的东西（快照不编造缺失事件）。
        if snapshot or gaps:
            return {
                **common,
                "mode": "snapshot",
                "events": [],
                "omitted": [],
                "visible": 0,
                "window": 0,
                "replay_available": False,
                "replay_unavailable_reason": "seq-gap" if gaps else "client-requested",
                "snapshot": self._snapshot(project, head),
            }

        rows: list[dict[str, Any]] = []
        omitted: list[int] = []
        window = [m for m in project.messages if lower < m.seq <= head]
        for message in sorted(window, key=lambda m: m.seq):
            scope = ProjectService._message_scope(  # noqa: SLF001 - 同一份可见性判定
                project, message, viewer, role
            )
            if not scope:
                omitted.append(message.seq)
                continue
            rows.append(_event_row(project, message, scope=scope, session_id=record.id))
        return {
            **common,
            "mode": "replay",
            "events": rows,
            "omitted": omitted,
            "visible": len(rows),
            "window": len(window),
            "replay_available": True,
            "replay_unavailable_reason": "",
            "snapshot": None,
        }

    @staticmethod
    def _snapshot(project: Project, head: int) -> dict[str, Any]:
        """当前状态读数——**只吃权威对象**（与 B4 的 ``_live_facts`` 同一批事实）。"""

        facts = ProjectService._live_facts(project)  # noqa: SLF001 - 同一份对账口径
        return {
            "head_seq": head,
            "at": time.time(),
            "tasks": facts["tasks"],
            "reviews": facts["reviews"],
            "artifacts": facts["artifacts"],
            "counts": {
                "tasks": len(project.tasks),
                "members": len([a for a in project.agents if not a.archived]),
                "artifacts": len(project.artifacts),
            },
        }

    # ── 关闭 / 归档（生命周期第 4、5 步） ────────────────────────────────
    def close(
        self,
        project_id: str,
        session_id: str,
        *,
        viewer: str,
        contract: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """关闭：不再接受追加，但**读得到**（留痕要留完整）。重复关是幂等的。"""

        self.negotiate(contract)
        record = self._bound_session(project_id, session_id)
        project = self._project(project_id)
        role = self._require_insider(project, viewer, what="关闭会话")
        if project.assistant_origin is not None:
            raise SessionRefusal("SESSION_NOT_AUTHORIZED", "assistant_project_execution_not_enabled")
        if role == ViewerRole.MEMBER.value and viewer != record.agent_id:
            raise SessionRefusal(
                "SESSION_NOT_AUTHORIZED",
                f"成员 {viewer!r} 不能关 {record.agent_id!r} 的会话（只有本人 / 负责人 / 用户）",
                viewer=viewer,
            )
        if record.state == "archived":
            raise SessionRefusal(
                "SESSION_CLOSED",
                f"会话 {session_id} 已归档——归档是终态，不再改状态",
                session_id=session_id,
                state=record.state,
            )
        if record.state == "open":
            record.state = "closed"
            record.closed_at = time.time()
            record.close_reason = str(reason or "")
            self.store.update(record)
        return {
            "ok": True,
            "readonly": False,
            "contract": SESSION_CONTRACT,
            "session": record.to_dict(),
            "idempotent": record.closed_at is not None and record.state == "closed",
        }

    def archive(self, project_id: str, session_id: str, *, viewer: str, contract: str) -> dict[str, Any]:
        """归档：终态。**归档不删**——事件流本来就在项目文件里，会话记录留在注册表里可查。"""

        self.negotiate(contract)
        record = self._bound_session(project_id, session_id)
        project = self._project(project_id)
        role = self._require_insider(project, viewer, what="归档会话")
        if project.assistant_origin is not None:
            raise SessionRefusal("SESSION_NOT_AUTHORIZED", "assistant_project_execution_not_enabled")
        if role == ViewerRole.MEMBER.value and viewer != record.agent_id:
            raise SessionRefusal(
                "SESSION_NOT_AUTHORIZED",
                f"成员 {viewer!r} 不能归档 {record.agent_id!r} 的会话（只有本人 / 负责人 / 用户）",
                viewer=viewer,
            )
        if record.state != "archived":
            record.state = "archived"
            if record.closed_at is None:
                record.closed_at = time.time()
            record.archived_at = time.time()
            self.store.update(record)
        return {
            "ok": True,
            "readonly": False,
            "contract": SESSION_CONTRACT,
            "session": record.to_dict(),
        }

    # ── 视图 ──────────────────────────────────────────────────────────────
    def detail(self, project_id: str, session_id: str, *, viewer: str, contract: str) -> dict[str, Any]:
        """会话描述符：身份 / 绑定 / 生命周期 / 水位。**只读。**"""

        self.negotiate(contract)
        record = self._bound_session(project_id, session_id)
        project = self._project(project_id)
        role = self._require_insider(project, viewer, what="读会话描述符")
        return {
            "ok": True,
            "readonly": True,
            "contract": SESSION_CONTRACT,
            "session": record.to_dict(),
            "project": project.id,
            "viewer": viewer,
            "role": role,
            "head_seq": int(project.seq),
        }

    def listing(self, project_id: str, *, viewer: str, contract: str) -> dict[str, Any]:
        """一个项目里现有的会话（**只读**，桌面与多宿主读同一份注册表）。"""

        self.negotiate(contract)
        project = self._project(project_id)
        role = self._require_insider(project, viewer, what="列会话")
        rows = [
            {
                "id": r.id,
                "agent_id": r.agent_id,
                "host": r.host,
                "state": r.state,
                "created_seq": r.created_seq,
                "created_at": r.created_at,
            }
            for r in sorted(self.store.list_for(project.id), key=lambda r: r.created_at)
        ]
        return {
            "ok": True,
            "readonly": True,
            "contract": SESSION_CONTRACT,
            "project": project.id,
            "viewer": viewer,
            "role": role,
            "count": len(rows),
            "sessions": rows,
        }
