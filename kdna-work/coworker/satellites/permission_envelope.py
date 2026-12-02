"""宿主侧引擎权限强制点 —— 读引擎自报的五类权限，并在**调用之前**据此拒绝。

阶段 **17l 第二步**（施工项 **B15**）。三份卫星 app-manifest 已经各自声明了一段
``permissions``（``satellite.permissions@1``，五类 ``READ / EGRESS / WRITE_LOCAL / EXEC /
EXTERNAL``，每类 ``{allowed, scope, limits}``，判据内容三仓逐字同源、哈希钉住）。那段声明
**自己不会拒绝任何一次调用** —— 本模块就是宿主侧的那一半：把声明读进来、判出「这次调用在不在
声明里」，不在就拒。施工单口径：**自报只用来收紧，绝不用来放宽**；缺省最严；fail closed。

四条不变式（逐条对着施工单的要求）：

1. **失败即拒**。声明缺失 / 读不出 / JSON 坏 / 不是对象 / schema 不认 / 五类不全 / 类形状不对 /
   ``allowed:true`` 却 ``scope:[]`` / scope 里有通配或裸域名或裸 origin —— 一律**拒绝**，
   并给**具名原因**（见本模块的 ``engine_permission_*`` 常量）。没有"读不到就当没问题"。
2. **自报只收紧**。判据用的**类别是宿主自己算的**（``risk.classify`` 的输出映射成五类之一），
   不是引擎说自己是哪一类。引擎把 ``READ`` 放行、把 ``WRITE_LOCAL`` 关掉，而这次调用实际写盘
   —— 判 ``WRITE_LOCAL``，拒。调用任何引擎工具都要走该引擎自己的工具面，surface 契约 §1.3
   把它定成 ``host.engine.call`` = **EXEC**，所以还要再叠一次 EXEC / ``host.engine.call``。
3. **落在漏斗里，不另开一条路**。判决由 ``PermissionEngine.evaluate`` 那条唯一漏斗出示
   （``engine_envelope`` 那一格），位置与硬底线 / 17i 受保护路径 / 17j 无人值守出网**并列**，
   在 ``_decide`` 之前返回 —— 所以任何 mode、会话允许列表、常设规则、17k 授权阶梯都**打不穿**
   它。本模块**只可能把一次调用变成"拒"**：返回的判决若写 ``allowed=True``，漏斗**不采纳**。
4. **不留暗箱**。每一次判决（放行的与拒绝的）都是一行 JSONL，落在 state 目录下（文件名见
   :data:`ENVELOPE_LEDGER_FILENAME`）。读数与判决同源。

**这一版是"最小可行第一步"（施工单第 5 条）**：声明读取 + 校验 + 拒绝 + 记录，**不改引擎
启动行为**。它拦得住"宿主发起的那一次调用越界"，**拦不住**引擎进程自己起的出网 / 自己 fork 的
子进程 / 自己的超时与并发 —— 那要等进程启动包装层（评估见证据文档 §B15）。"还没拦住什么"
写在 :data:`NOT_ENFORCED` 里，机器可读，不许含糊。
"""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

# ── 词表 ──────────────────────────────────────────────────────────────────────

#: 本模块唯一认识的声明 schema。不认识的一律拒（不猜、不降级解析）。
PERMISSION_SCHEMA = "satellite.permissions@1"

#: 五类，顺序固定（负向对照⑥打的"某类整个缺失"就是这张表里少一个）。
ENGINE_PERMISSION_CLASSES: tuple[str, ...] = (
    "READ",
    "EGRESS",
    "WRITE_LOCAL",
    "EXEC",
    "EXTERNAL",
)

#: surface 契约 §1.3 把"调该引擎自己的工具面"定成这一类 + 这个具名 token。每一次引擎工具
#: 调用都叠这一次判定 —— 于是"引擎把 EXEC 关掉"就等于"这个引擎不许被驱动"，是它的选择，
#: 不是宿主的例外。
ENGINE_CALL_CHANNEL = "host.engine.call"
ENGINE_CALL_CLASS = "EXEC"

# 稳定拒绝原因（负向对照直接核字符串，避免"红是红了但红错地方"）。
R_DECLARATION_MISSING = "engine_permissions_missing"
R_DECLARATION_UNREADABLE = "engine_permissions_unreadable"
R_DECLARATION_CORRUPT = "engine_permissions_corrupt"
R_DECLARATION_NOT_OBJECT = "engine_permissions_not_object"
R_DECLARATION_SCHEMA = "engine_permissions_unknown_schema"
R_DECLARATION_DEFAULT_POLICY = "engine_permissions_lax_default_policy"
R_CLASSES_MISSING = "engine_permissions_classes_missing"
R_CLASS_MISSING = "engine_permission_class_missing"
R_CLASS_SHAPE = "engine_permission_class_malformed"
R_CLASS_ALLOWED_TYPE = "engine_permission_allowed_not_bool"
R_SCOPE_TYPE = "engine_permission_scope_not_list"
R_SCOPE_EMPTY_ALLOWED = "engine_permission_allowed_with_empty_scope"
R_SCOPE_WILDCARD = "engine_permission_scope_wildcard"
R_SCOPE_BARE_HOST = "engine_permission_scope_bare_host"
R_SCOPE_BARE_ORIGIN = "engine_permission_scope_bare_origin"
R_SCOPE_FORBIDDEN_TOKEN = "engine_permission_scope_forbidden_token"
R_SCOPE_ENTRY_SHAPE = "engine_permission_scope_entry_malformed"
R_LIMITS_SHAPE = "engine_permission_limits_not_object"
R_LIMITS_VALUE = "engine_permission_limit_not_numeric"
R_LIMITS_EMPTY_ALLOWED = "engine_permission_allowed_without_limits"
R_UNKNOWN_CLASS = "engine_permission_unknown_class"
R_CLASS_DISALLOWED = "engine_permission_class_disallowed"
R_TARGET_ABSENT = "engine_permission_target_absent"
R_TARGET_MALFORMED = "engine_permission_target_malformed"
R_TARGET_OUT_OF_SCOPE = "engine_permission_target_out_of_scope"
R_LIMIT_EXCEEDED = "engine_permission_limit_exceeded"

#: 本机沙箱强制**还没做到**的事 —— 机器可读，写进证据与呈现面，不许写成"已强制"。
NOT_ENFORCED: tuple[str, ...] = (
    "the engine process's own outbound sockets (it is still started as a normal stdio child)",
    "sub-processes the engine forks itself (concurrency / pids)",
    "the engine's own wall-clock and its internal call counting",
    "anything an engine does without going through a host-mediated tool call",
)

_WILDCARD_CHARS = ("*", "?", "[", "]", "{", "}")
#: 与 kit-vars 的 ``egress.forbiddenAllowlistTokens`` 同源口径：这些 token 在任何 scope 里
#: 都代表"这一类"，不是"这一个"。
_FORBIDDEN_SCOPE_TOKENS = ("0.0.0.0", "<all_urls>", "localhost", "file://", "*")
_HOST_CHARS_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_BARE_HOST_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+$")
_PLACEHOLDER_RE = re.compile(r"^<[A-Za-z0-9_.-]+>$")
_BINARY_RE = re.compile(r"^[A-Za-z0-9._+-]+$")
_HOST_TOKEN_RE = re.compile(r"^host\.[A-Za-z0-9_.:-]+$")
# scheme + 可选 host:port（port 可以是 ``3300-3399`` 这样的区间）+ path
_URL_RE = re.compile(
    r"^(?P<scheme>https?)://(?P<host>[^/:]+)(?::(?P<port>\d+(?:-\d+)?))?(?P<path>/.*)?$"
)
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_LABELED_RE = re.compile(r"^[A-Za-z0-9._-]+:\s+(?P<rest>.+)$")

#: 「限量」这个名字 → 调用方给的用量读数键。宿主只强制作它看得见的四个。
_LIMIT_TO_USAGE: Mapping[str, str] = {
    "maxConcurrent": "concurrent",
    "maxCallsPerRun": "calls_this_run",
    "maxDurationSeconds": "duration_seconds",
    "maxArtifactBytes": "artifact_bytes",
    "maxResponseBytes": "response_bytes",
}

ENVELOPE_LEDGER_FILENAME = "engine-permission-ledger.jsonl"


# ── 数据结构 ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class EngineClass:
    """一个风险类的声明，已校验。``scope`` 里的每一项都是**具名目标**。"""

    name: str
    allowed: bool
    scope: tuple[str, ...]
    limits: Mapping[str, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "scope": list(self.scope),
            "limits": dict(self.limits),
        }


@dataclass(frozen=True)
class EnginePermissions:
    """一个引擎的整段 ``permissions``，**已校验**。``ok=False`` 时 ``reason`` 具名。"""

    engine_id: str
    manifest_path: str
    ok: bool
    reason: str = ""
    detail: str = ""
    schema: str = ""
    classes: Mapping[str, EngineClass] = field(default_factory=dict)

    def class_of(self, name: str) -> Optional[EngineClass]:
        return self.classes.get(str(name or "").strip().upper())

    def to_dict(self) -> dict[str, Any]:
        return {
            "engineId": self.engine_id,
            "manifestPath": self.manifest_path,
            "ok": self.ok,
            "reason": self.reason,
            "detail": self.detail,
            "schema": self.schema,
            "classes": {n: c.to_dict() for n, c in self.classes.items()},
        }


@dataclass(frozen=True)
class EnvelopeVerdict:
    """一次调用的判决。``allowed=False`` 时 ``reason`` 是稳定标识、``text`` 是人读句子。"""

    allowed: bool
    reason: str = ""
    detail: str = ""
    engine_id: str = ""
    class_name: str = ""
    target: str = ""
    limit: str = ""
    limit_value: float = 0.0
    observed: float = 0.0

    @property
    def text(self) -> str:
        """人读的一句话：**哪台引擎 / 哪一类 / 哪个目标 / 为什么**。"""

        if self.allowed:
            return (
                f"engine permission envelope allows {self.class_name} "
                f"{self.target or '<no target>'} on {self.engine_id or 'engine'}"
            )
        base = (
            f"engine permission envelope refused: {self.reason} "
            f"(engine={self.engine_id or 'unknown'}, class={self.class_name or 'unknown'}, "
            f"target={self.target or '<none>'})"
        )
        if self.reason == R_LIMIT_EXCEEDED:
            base += f" -- limit {self.limit}={self.limit_value:g}, observed {self.observed:g}"
        if self.detail:
            base += f" -- {self.detail}"
        return base

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "detail": self.detail,
            "engineId": self.engine_id,
            "class": self.class_name,
            "target": self.target,
            "limit": self.limit,
            "limitValue": self.limit_value,
            "observed": self.observed,
        }


@dataclass(frozen=True)
class EngineCallRequest:
    """把一次宿主侧调用归一成"引擎 + 类别 + 具名目标"（外加必须叠加判定的类别）。"""

    engine_id: str
    class_name: str
    target: str
    also: tuple[tuple[str, str], ...] = ()
    usage: Mapping[str, float] = field(default_factory=dict)
    tool: str = ""
    source: str = ""


# ── 校验：具名目标 ────────────────────────────────────────────────────────────


def _scope_entry_defect(entry: Any) -> Optional[tuple[str, str]]:
    """这项 scope 是不是**一个具名目标**。不是就返回 ``(具名原因, 细节)``。

    判据（负向对照②打的就是这条）：通配 / glob、裸域名、裸 origin、被禁 token、以及不属于
    四种 token 形状也不是一个带资源路径的 URL —— 一律拒。
    """

    if not isinstance(entry, str) or not entry.strip():
        return R_SCOPE_ENTRY_SHAPE, f"scope entry is not a non-empty string: {entry!r}"
    text = entry.strip()
    if any(char in text for char in _WILDCARD_CHARS):
        return (
            R_SCOPE_WILDCARD,
            f"{text!r} carries a wildcard/glob - scope must name one target, not a class",
        )
    if any(char.isspace() for char in text):
        # ``<label>: <url>`` 是唯一允许空白的形状，下面单独处理。
        labeled = _LABELED_RE.match(text)
        if not labeled:
            return R_SCOPE_ENTRY_SHAPE, f"{text!r} carries whitespace"
        text_rest = labeled.group("rest").strip()
    else:
        text_rest = text
    lowered = text_rest.lower()
    for token in _FORBIDDEN_SCOPE_TOKENS:
        if lowered == token or lowered.startswith(f"{token}:"):
            return (
                R_SCOPE_FORBIDDEN_TOKEN,
                f"{text!r} uses the forbidden token {token!r} - it names a class of targets",
            )
    if text_rest.startswith("host."):
        # ``host.<capability>`` 没有冒号 —— 必须在裸域名判据之前拦下，否则
        # ``host.context.get`` 会被误读成一个主机名。
        if not _HOST_TOKEN_RE.match(text_rest):
            return R_SCOPE_ENTRY_SHAPE, f"{text!r} is not a well-formed host token"
        return None
    if text_rest.startswith(("proc:", "path:")):
        kind, _, value = text_rest.partition(":")
        if kind == "proc":
            if not _BINARY_RE.match(value):
                return R_SCOPE_ENTRY_SHAPE, f"{text!r} is not a well-formed proc token"
            return None
        if not _PLACEHOLDER_RE.match(value):
            return (
                R_SCOPE_ENTRY_SHAPE,
                f"{text!r} is not a named path placeholder (expected path:<name>)",
            )
        return None
    if _SCHEME_RE.match(text_rest):
        scheme = text_rest.split("://", 1)[0].lower()
        if scheme not in ("http", "https"):
            return (
                R_SCOPE_FORBIDDEN_TOKEN,
                f"{text!r} uses the {scheme!r} scheme - an engine envelope names http(s) "
                f"destinations only",
            )
        parsed = _parse_url(text_rest)
        if parsed is None:
            return R_SCOPE_ENTRY_SHAPE, f"{text!r} is not a parseable URL target"
        # 被禁 token 也要按**主机**看：``http://localhost:8080/api/`` 与 ``localhost`` 是同一个
        # "这一类目的地"的代名词，kit-vars 的 forbiddenAllowlistTokens 就是这么用的。
        if parsed["host"] in _FORBIDDEN_SCOPE_TOKENS:
            return (
                R_SCOPE_FORBIDDEN_TOKEN,
                f"{text!r} reaches the forbidden host {parsed['host']!r} - a host-enforced "
                f"envelope binds the loopback literal, never an alias",
            )
        if parsed["path"] in ("", "/"):
            return (
                R_SCOPE_BARE_ORIGIN,
                f"{text!r} has no resource path - a bare origin names a whole service",
            )
        return None
    if _HOST_CHARS_RE.match(text_rest) and _BARE_HOST_RE.match(text_rest):
        return (
            R_SCOPE_BARE_HOST,
            f"{text!r} is a bare domain - it names every page of that host, not one target",
        )
    return (
        R_SCOPE_ENTRY_SHAPE,
        f"{text!r} is neither a host/proc/path token nor a URL with a resource path",
    )


# ── 校验：整段声明 ────────────────────────────────────────────────────────────


def _bad(
    reason: str, detail: str, *, engine_id: str = "", manifest_path: str = "", schema: str = ""
) -> EnginePermissions:
    return EnginePermissions(
        engine_id=engine_id,
        manifest_path=manifest_path,
        ok=False,
        reason=reason,
        detail=detail,
        schema=schema,
    )


def _coerce_limits(
    raw: Any, *, class_name: str
) -> tuple[Optional[dict[str, float]], Optional[tuple[str, str]]]:
    if not isinstance(raw, dict):
        return None, (
            R_LIMITS_SHAPE,
            f"class {class_name} declares limits as {type(raw).__name__}, not an object",
        )
    out: dict[str, float] = {}
    for key, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None, (
                R_LIMITS_VALUE,
                f"class {class_name} limit {key!r} is {value!r}, not a number",
            )
        if not math.isfinite(float(value)) or float(value) < 0:
            return None, (
                R_LIMITS_VALUE,
                f"class {class_name} limit {key!r} is {value!r}, not a finite non-negative number",
            )
        out[str(key)] = float(value)
    return out, None


def parse_engine_permissions(
    raw: Any, *, engine_id: str = "", manifest_path: str = ""
) -> EnginePermissions:
    """把一段 ``permissions`` **严格**解析成五类；任何不合规都返回 ``ok=False`` + 具名原因。

    这是 fail-closed 的全部实现：形状不认就拒，**不猜、不降级、不"读不到就当没问题"**。
    """

    if raw is None:
        return _bad(
            R_DECLARATION_MISSING,
            "the engine declared no `permissions` block at all",
            engine_id=engine_id,
            manifest_path=manifest_path,
        )
    if not isinstance(raw, dict):
        return _bad(
            R_DECLARATION_NOT_OBJECT,
            f"`permissions` is a {type(raw).__name__}, not an object",
            engine_id=engine_id,
            manifest_path=manifest_path,
        )
    schema = raw.get("schema", "")
    if schema != PERMISSION_SCHEMA:
        return _bad(
            R_DECLARATION_SCHEMA,
            f"unknown permissions schema {schema!r} (only {PERMISSION_SCHEMA!r} is understood)",
            engine_id=engine_id,
            manifest_path=manifest_path,
        )
    default_policy = str(raw.get("defaultPolicy", "strictest")).strip().lower()
    if default_policy != "strictest":
        return _bad(
            R_DECLARATION_DEFAULT_POLICY,
            f"defaultPolicy is {default_policy!r}; a host only accepts the strictest default",
            engine_id=engine_id,
            manifest_path=manifest_path,
            schema=schema,
        )
    classes_raw = raw.get("classes")
    if not isinstance(classes_raw, dict):
        return _bad(
            R_CLASSES_MISSING,
            f"`classes` is a {type(classes_raw).__name__}, not an object of five classes",
            engine_id=engine_id,
            manifest_path=manifest_path,
            schema=schema,
        )
    classes: dict[str, EngineClass] = {}
    for name in ENGINE_PERMISSION_CLASSES:
        if name not in classes_raw:
            # 负向对照⑥：缺一类就是拒，不是"当作最严"。
            return _bad(
                R_CLASS_MISSING,
                f"class {name} is absent - an undeclared class is indistinguishable from an "
                f"oversight, and this host refuses to guess",
                engine_id=engine_id,
                manifest_path=manifest_path,
                schema=schema,
            )
        cls_raw = classes_raw[name]
        if not isinstance(cls_raw, dict):
            return _bad(
                R_CLASS_SHAPE,
                f"class {name} is a {type(cls_raw).__name__}, not an object",
                engine_id=engine_id,
                manifest_path=manifest_path,
                schema=schema,
            )
        allowed = cls_raw.get("allowed")
        if not isinstance(allowed, bool):
            return _bad(
                R_CLASS_ALLOWED_TYPE,
                f"class {name} declares allowed={allowed!r}, which is not a boolean",
                engine_id=engine_id,
                manifest_path=manifest_path,
                schema=schema,
            )
        scope_raw = cls_raw.get("scope")
        if not isinstance(scope_raw, list):
            return _bad(
                R_SCOPE_TYPE,
                f"class {name} declares scope as {type(scope_raw).__name__}, not a list",
                engine_id=engine_id,
                manifest_path=manifest_path,
                schema=schema,
            )
        limits, limit_defect = _coerce_limits(cls_raw.get("limits"), class_name=name)
        if limit_defect is not None:
            return _bad(
                limit_defect[0],
                limit_defect[1],
                engine_id=engine_id,
                manifest_path=manifest_path,
                schema=schema,
            )
        assert limits is not None  # narrowed by limit_defect
        # 负向对照①：放行却没有任何具名目标 = 无限授权，拒。
        if allowed and not scope_raw:
            return _bad(
                R_SCOPE_EMPTY_ALLOWED,
                f"class {name} is allowed but declares scope:[] - that would permit every "
                f"target of the class, so it is refused rather than read as 'anything goes'",
                engine_id=engine_id,
                manifest_path=manifest_path,
                schema=schema,
            )
        if allowed and not limits:
            return _bad(
                R_LIMITS_EMPTY_ALLOWED,
                f"class {name} is allowed but declares no numeric ceilings",
                engine_id=engine_id,
                manifest_path=manifest_path,
                schema=schema,
            )
        scope: list[str] = []
        for entry in scope_raw:
            defect = _scope_entry_defect(entry)
            if defect is not None:
                # 负向对照②：通配 / 裸域名 / 裸 origin 出现在 scope 里 —— 整段声明作废。
                return _bad(
                    defect[0],
                    f"class {name}: {defect[1]}",
                    engine_id=engine_id,
                    manifest_path=manifest_path,
                    schema=schema,
                )
            scope.append(str(entry).strip())
        classes[name] = EngineClass(
            name=name, allowed=bool(allowed), scope=tuple(scope), limits=dict(limits)
        )
    return EnginePermissions(
        engine_id=engine_id,
        manifest_path=manifest_path,
        ok=True,
        reason="",
        detail="five classes declared and well-formed",
        schema=schema,
        classes=classes,
    )


# ── 载入：从 app-manifest 读那一段 ────────────────────────────────────────────


def load_engine_permissions(manifest_path: Any, *, engine_id: str = "") -> EnginePermissions:
    """读一个 app-manifest 的 ``permissions`` 段。**任何一步失败都返回 ``ok=False``**。

    负向对照⑤打的就是这条：文件缺失 / 不是 JSON / 根不是对象 / 没有 ``permissions`` 键。
    """

    path_text = str(manifest_path or "").strip()
    if not path_text:
        return _bad(
            R_DECLARATION_MISSING,
            "no manifest path was configured for this engine",
            engine_id=engine_id,
        )
    path = Path(path_text).expanduser()
    if not path.is_file():
        return _bad(
            R_DECLARATION_MISSING,
            f"manifest is absent at {path_text}",
            engine_id=engine_id,
            manifest_path=path_text,
        )
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - permissions/short reads
        return _bad(
            R_DECLARATION_UNREADABLE,
            f"manifest unreadable at {path_text}: {type(exc).__name__}",
            engine_id=engine_id,
            manifest_path=path_text,
        )
    try:
        raw = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return _bad(
            R_DECLARATION_CORRUPT,
            f"manifest is not valid JSON at {path_text}",
            engine_id=engine_id,
            manifest_path=path_text,
        )
    if not isinstance(raw, dict):
        return _bad(
            R_DECLARATION_NOT_OBJECT,
            f"manifest root is a {type(raw).__name__}, not an object",
            engine_id=engine_id,
            manifest_path=path_text,
        )
    app = raw.get("app") if isinstance(raw.get("app"), dict) else {}
    resolved_id = engine_id or str(app.get("id", "") or "")
    if "permissions" not in raw:
        return _bad(
            R_DECLARATION_MISSING,
            "manifest carries no `permissions` block",
            engine_id=resolved_id,
            manifest_path=path_text,
        )
    return parse_engine_permissions(
        raw.get("permissions"), engine_id=resolved_id, manifest_path=path_text
    )


# ── 判定：这次调用在不在声明里 ────────────────────────────────────────────────


def _parse_url(value: str) -> Optional[dict[str, Any]]:
    match = _URL_RE.match(value)
    if not match:
        return None
    port_raw = match.group("port")
    if port_raw:
        if "-" in port_raw:
            low, _, high = port_raw.partition("-")
            port_min, port_max = int(low), int(high)
        else:
            port_min = port_max = int(port_raw)
    else:
        port_min = port_max = 443 if match.group("scheme") == "https" else 80
    if port_min > port_max:
        port_min, port_max = port_max, port_min
    return {
        "scheme": match.group("scheme").lower(),
        "host": match.group("host").lower(),
        "port_min": port_min,
        "port_max": port_max,
        "path": match.group("path") or "",
    }


def _split_labeled(entry: str) -> str:
    """``self-engine-loopback: http://...`` 这种带具名标签的形状 → 取出 URL 那一半。"""

    labeled = _LABELED_RE.match(entry)
    if labeled:
        rest = labeled.group("rest").strip()
        if _SCHEME_RE.match(rest):
            return rest
    return entry


def target_matches_scope(target: str, entry: str) -> bool:
    """请求的具名目标是否落在这一条 scope 上。**不做任何通配**。"""

    scope_side = _split_labeled(str(entry).strip())
    want = str(target or "").strip()
    if not want or not scope_side:
        return False
    if want.startswith("host.") or want.startswith("proc:"):
        return want == scope_side
    if want.startswith("path:"):
        # ``path:<placeholder>`` 是**调用方具名的路径**：本格只判"引擎声明了它可以碰调用方
        # 具名的路径"，**具体哪一个目录**由宿主既有的 writable-root 规则（
        # ``PermissionEngine._under_writable_root`` / 17i 受保护路径）负责。本格不重复实现
        # 路径绑定，也不假装验过它。
        return scope_side.startswith("path:")
    if _SCHEME_RE.match(want):
        parsed_want = _parse_url(want)
        parsed_scope = _parse_url(scope_side) if _SCHEME_RE.match(scope_side) else None
        if parsed_want is None or parsed_scope is None:
            return False
        if parsed_want["scheme"] != parsed_scope["scheme"]:
            return False
        if parsed_want["host"] != parsed_scope["host"]:
            return False
        if not (parsed_scope["port_min"] <= parsed_want["port_min"] <= parsed_scope["port_max"]):
            return False
        scope_path = parsed_scope["path"]
        want_path = parsed_want["path"] or "/"
        if scope_path.endswith("/"):
            return want_path.startswith(scope_path)
        return want_path == scope_path
    return False


def check_limits(
    limits: Mapping[str, float],
    usage: Mapping[str, float],
    *,
    class_name: str,
    engine_id: str,
    target: str,
) -> Optional[EnvelopeVerdict]:
    """用量超过任何一条声明的天花板 → 拒，并说出**是哪一条、天花板多少、实际多少**。"""

    for limit_name, ceiling in limits.items():
        usage_key = _LIMIT_TO_USAGE.get(limit_name)
        if usage_key is None:
            continue  # 宿主看不见的限量：如实跳过（见 NOT_ENFORCED），不假装强制作。
        observed = usage.get(usage_key)
        if observed is None:
            continue
        try:
            observed_value = float(observed)
        except (TypeError, ValueError):
            continue
        if observed_value > float(ceiling):
            return EnvelopeVerdict(
                allowed=False,
                reason=R_LIMIT_EXCEEDED,
                detail=(
                    f"the {class_name} ceiling {limit_name} is {float(ceiling):g} but this call "
                    f"observes {observed_value:g}"
                ),
                engine_id=engine_id,
                class_name=class_name,
                target=target,
                limit=limit_name,
                limit_value=float(ceiling),
                observed=observed_value,
            )
    return None


def evaluate_engine_call(
    permissions: Optional[EnginePermissions],
    *,
    engine_id: str = "",
    class_name: str,
    target: str = "",
    usage: Optional[Mapping[str, float]] = None,
) -> EnvelopeVerdict:
    """一次调用的判决。**声明不 ok 就直接拒**（fail closed），再判类别 / 目标 / 限量。"""

    if permissions is None or not permissions.ok:
        reason = (
            permissions.reason if permissions is not None else R_DECLARATION_MISSING
        ) or R_DECLARATION_MISSING
        detail = (
            permissions.detail
            if permissions is not None
            else "no engine permissions were loaded for this engine"
        )
        return EnvelopeVerdict(
            allowed=False,
            reason=reason,
            detail=detail,
            engine_id=engine_id or (permissions.engine_id if permissions else ""),
            class_name=str(class_name or ""),
            target=str(target or ""),
        )
    resolved_id = permissions.engine_id or engine_id
    name = str(class_name or "").strip().upper()
    if name not in ENGINE_PERMISSION_CLASSES:
        return EnvelopeVerdict(
            allowed=False,
            reason=R_UNKNOWN_CLASS,
            detail=f"{class_name!r} is not one of {', '.join(ENGINE_PERMISSION_CLASSES)}",
            engine_id=resolved_id,
            class_name=str(class_name or ""),
            target=str(target or ""),
        )
    declaration = permissions.classes.get(name)
    if declaration is None:
        return EnvelopeVerdict(
            allowed=False,
            reason=R_CLASS_MISSING,
            detail=f"class {name} is not declared by this engine",
            engine_id=resolved_id,
            class_name=name,
            target=str(target or ""),
        )
    want = str(target or "").strip()
    if not want:
        return EnvelopeVerdict(
            allowed=False,
            reason=R_TARGET_ABSENT,
            detail="this call names no target, so nothing can be proven to be in scope",
            engine_id=resolved_id,
            class_name=name,
        )
    if any(char in want for char in _WILDCARD_CHARS) or any(char.isspace() for char in want):
        # 请求侧也走同一条具名目标判据：一个通配目标不是"命中得更多"，是根本没被具名。
        return EnvelopeVerdict(
            allowed=False,
            reason=R_TARGET_MALFORMED,
            detail=f"{want!r} is not a named target (wildcard/glob or whitespace)",
            engine_id=resolved_id,
            class_name=name,
            target=want,
        )
    if not declaration.allowed:
        return EnvelopeVerdict(
            allowed=False,
            reason=R_CLASS_DISALLOWED,
            detail=f"the engine declares {name} allowed:false (scope is empty by design)",
            engine_id=resolved_id,
            class_name=name,
            target=want,
        )
    if not any(target_matches_scope(want, entry) for entry in declaration.scope):
        return EnvelopeVerdict(
            allowed=False,
            reason=R_TARGET_OUT_OF_SCOPE,
            detail=(
                f"{want!r} is not one of this engine's declared {name} targets "
                f"({', '.join(declaration.scope)})"
            ),
            engine_id=resolved_id,
            class_name=name,
            target=want,
        )
    limit_verdict = check_limits(
        declaration.limits,
        usage or {},
        class_name=name,
        engine_id=resolved_id,
        target=want,
    )
    if limit_verdict is not None:
        return limit_verdict
    return EnvelopeVerdict(
        allowed=True,
        reason="",
        detail=f"{name} target {want!r} is inside the declared scope",
        engine_id=resolved_id,
        class_name=name,
        target=want,
    )


# ── 台账（决策记录 + 每次运行的计数） ─────────────────────────────────────────


class EngineEnvelopeLedger:
    """每一次判决一行 JSONL；同一份对象也持有"每次运行"的计数。

    ``path=None`` → 只记内存（测试与"不要落盘"的调用方）。给了路径才写盘，**懒建目录**。
    计数是进程内的（服务重启即空，与 HUD 的后台登记表同一个口径，不假装持久）。
    """

    def __init__(self, path: Optional[Any] = None) -> None:
        self.path = Path(path) if path else None
        self._calls: dict[tuple[str, str], int] = {}
        self._rows: list[dict[str, Any]] = []

    # -- counters -------------------------------------------------------------
    def note_call(self, engine_id: str, class_name: str) -> int:
        key = (str(engine_id), str(class_name).upper())
        self._calls[key] = self._calls.get(key, 0) + 1
        return self._calls[key]

    def calls(self, engine_id: str, class_name: str) -> int:
        return self._calls.get((str(engine_id), str(class_name).upper()), 0)

    def snapshot(self) -> dict[str, Any]:
        return {
            "calls": {f"{e}/{c}": n for (e, c), n in sorted(self._calls.items())},
            "rows": len(self._rows),
            "records_to": str(self.path) if self.path else None,
        }

    # -- recording ------------------------------------------------------------
    def record(
        self, verdict: EnvelopeVerdict, *, tool: str = "", source: str = ""
    ) -> dict[str, Any]:
        row = {
            "ts": round(time.time(), 6),
            "tool": tool,
            "source": source,
            **verdict.to_dict(),
        }
        self._rows.append(row)
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            except OSError:
                # 记录失败不改变判决（判决已经出了），但要说出来：读数里看得见。
                row["record_error"] = "ledger write failed"
        return row

    def rows(self) -> list[dict[str, Any]]:
        return list(self._rows)


# ── 引擎 → 声明：在册登记表 ──────────────────────────────────────────────────


class EngineEnvelopeRegistry:
    """``引擎 id → 它的 app-manifest 路径``，外加按 (路径, mtime, size) 缓存的解析结果。

    数据来源只有一个：``satellites/discovery`` 发现的那批在册卫星（``satellites.json`` 注册表）。
    **未登记的东西不是本强制点的对象** —— 这是本次登记的在册范围，不许含糊成"全都在管"。
    """

    def __init__(
        self,
        discover: Optional[Callable[[], Iterable[Any]]] = None,
        *,
        manifests: Optional[Mapping[str, Any]] = None,
        refresh_seconds: float = 5.0,
    ) -> None:
        if discover is None and not manifests:
            from .discovery import discover_satellites as discover  # keep import graph thin
        self._discover = discover
        self._static: dict[str, str] = {
            str(k): str(v) for k, v in (manifests or {}).items()
        }
        self._cache: dict[tuple[str, int, int], EnginePermissions] = {}
        self._refresh_seconds = max(0.0, float(refresh_seconds))
        self._discovered_at = 0.0
        self._discovered: dict[str, str] = {}

    def manifests(self) -> dict[str, str]:
        """当前在册的 ``引擎 id → manifest 路径``。"""

        out: dict[str, str] = dict(self._static)
        if self._static:
            return out
        if (
            self._refresh_seconds > 0
            and self._discovered
            and (time.monotonic() - self._discovered_at) < self._refresh_seconds
        ):
            return dict(self._discovered)
        try:
            discovered = list(self._discover()) if self._discover is not None else []
        except Exception:  # noqa: BLE001 - discovery degrades to "nothing registered"
            discovered = []
        for app in discovered:
            engine_id = str(getattr(app, "id", "") or "")
            if not engine_id:
                continue
            out[engine_id] = str(getattr(app, "manifest_path", "") or "")
        self._discovered = dict(out)
        self._discovered_at = time.monotonic()
        return out

    def permissions_for(self, engine_id: str) -> EnginePermissions:
        path_text = self.manifests().get(str(engine_id))
        if path_text is None:
            return _bad(
                R_DECLARATION_MISSING,
                f"engine {engine_id!r} is not a registered satellite, so it declares no "
                f"permission envelope",
                engine_id=str(engine_id),
            )
        if not path_text:
            return _bad(
                R_DECLARATION_MISSING,
                f"engine {engine_id!r} is registered without a manifest path",
                engine_id=str(engine_id),
            )
        try:
            stat = Path(path_text).expanduser().stat()
            cache_key = (path_text, int(stat.st_mtime_ns), int(stat.st_size))
        except OSError:
            return _bad(
                R_DECLARATION_MISSING,
                f"engine {engine_id!r} manifest is absent at {path_text}",
                engine_id=str(engine_id),
                manifest_path=path_text,
            )
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        permissions = load_engine_permissions(path_text, engine_id=str(engine_id))
        self._cache = {cache_key: permissions}  # 只留最近一次，避免无界增长
        return permissions

    def known_ids(self) -> set[str]:
        return set(self.manifests())


# ── 把一次工具调用归一成"引擎 + 类别 + 具名目标" ─────────────────────────────

_URL_ARG_NAMES = ("url", "endpoint", "href", "uri")
_PATH_ARG_NAMES = ("path", "file", "file_path", "filepath", "out_dir", "outdir", "dir")


def _tool_id(tool_name: str, metadata: Any) -> str:
    """分类用的工具名：优先调用方给的，其次 metadata 上的（MCP 包装器两者都有）。"""

    text = str(tool_name or "")
    if text:
        return text
    name = getattr(metadata, "name", "")
    if isinstance(name, str) and name:
        return name
    meta = getattr(metadata, "metadata", None) or {}
    source = meta.get("mcp_source") if isinstance(meta, dict) else None
    if isinstance(source, dict):
        return str(source.get("tool", ""))
    return ""


def host_risk_class(tool_name: str, metadata: Any = None) -> str:
    """宿主自己的风险类别 → 五类词表里的名字。**引擎的自报不参与这一步。**"""

    from ..risk import classify

    value = str(classify(_tool_id(tool_name, metadata), metadata).value).upper()
    return value if value in ENGINE_PERMISSION_CLASSES else "EXTERNAL"


def _first_arg(arguments: Mapping[str, Any], names: Iterable[str]) -> str:
    for name in names:
        value = arguments.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if value is not None and not isinstance(value, (dict, list)):
            text = str(value).strip()
            if text:
                return text
    return ""


def engine_id_for_call(
    tool_name: str, metadata: Any = None, *, known: Optional[Iterable[str]] = None
) -> str:
    """这次调用属于哪台在册引擎；不属于任何在册引擎 → 空串（本强制点不管它）。"""

    ids = set(known) if known is not None else None
    candidates: list[str] = []
    meta = getattr(metadata, "metadata", None) or {}
    source = meta.get("mcp_source") if isinstance(meta, dict) else None
    if isinstance(source, dict) and source.get("server"):
        candidates.append(str(source["server"]))
    text = str(tool_name or "")
    if text.startswith("mcp__"):
        candidates.append(text[len("mcp__"):].split("__", 1)[0])
    for candidate in candidates:
        if ids is None or candidate in ids:
            return candidate
    return ""


def request_for_call(
    tool_name: str,
    arguments: Mapping[str, Any],
    metadata: Any,
    *,
    engine_id: str,
    usage: Optional[Mapping[str, float]] = None,
) -> EngineCallRequest:
    """把一次宿主侧调用归一成 ``(类别, 具名目标)``。

    **类别来自宿主自己的判定**（``risk.classify``），不是引擎说自己是哪一类 —— 这是
    "自报只收紧"最要紧的一格：引擎把 ``READ`` 放行、把 ``WRITE_LOCAL`` 关掉，而这次调用
    实际写盘，这里判的就是 ``WRITE_LOCAL``。
    """

    args = dict(arguments or {})
    host_class = host_risk_class(tool_name, metadata)
    if host_class in ("EGRESS", "EXTERNAL"):
        target = _first_arg(args, _URL_ARG_NAMES) or ENGINE_CALL_CHANNEL
    elif host_class in ("READ", "WRITE_LOCAL"):
        path = _first_arg(args, _PATH_ARG_NAMES)
        target = f"path:{path}" if path else ENGINE_CALL_CHANNEL
    else:
        target = ENGINE_CALL_CHANNEL
    # surface 契约 §1.3：调引擎自己的工具面就是 ``host.engine.call``（EXEC）。非 EXEC 的
    # 效果类再叠这一次判定；已经判 EXEC 的不重复。
    also: tuple[tuple[str, str], ...] = ()
    if host_class != ENGINE_CALL_CLASS:
        also = ((ENGINE_CALL_CLASS, ENGINE_CALL_CHANNEL),)
    return EngineCallRequest(
        engine_id=str(engine_id),
        class_name=host_class,
        target=target,
        also=also,
        usage=dict(usage or {}),
        tool=str(tool_name or ""),
        source="mcp",
    )


def evaluate_request(
    permissions: Optional[EnginePermissions],
    request: EngineCallRequest,
    *,
    ledger: Optional[EngineEnvelopeLedger] = None,
) -> Optional[EnvelopeVerdict]:
    """判定一次归一化请求；``ledger`` 给了就记一笔。**返回第一个拒绝**，否则 ``None``。"""

    requirements = [(request.class_name, request.target), *request.also]
    refusal: Optional[EnvelopeVerdict] = None
    for class_name, target in requirements:
        usage = dict(request.usage)
        if ledger is not None:
            # ``calls_this_run`` 是**这次调用的序号**（1 起），所以是"已放行次数 + 1"。
            usage["calls_this_run"] = max(
                float(usage.get("calls_this_run", 0) or 0),
                float(ledger.calls(request.engine_id, class_name)) + 1.0,
            )
        verdict = evaluate_engine_call(
            permissions,
            engine_id=request.engine_id,
            class_name=class_name,
            target=target,
            usage=usage,
        )
        if ledger is not None:
            ledger.record(verdict, tool=request.tool, source=request.source)
        if not verdict.allowed and refusal is None:
            refusal = verdict
    if refusal is not None:
        return refusal
    # 全部通过：把这次调用计入"每次运行"的计数（下一格才看得见它）。
    if ledger is not None:
        for class_name, _target in requirements:
            ledger.note_call(request.engine_id, class_name)
    return None


# ── 接进漏斗的那一格 ─────────────────────────────────────────────────────────


def make_engine_envelope_resolver(
    *,
    registry: Optional[EngineEnvelopeRegistry] = None,
    ledger: Optional[EngineEnvelopeLedger] = None,
    usage_for: Optional[Callable[[str, str, Mapping[str, Any]], Mapping[str, float]]] = None,
) -> Callable[[str, Mapping[str, Any], Any], Optional[EnvelopeVerdict]]:
    """返回 ``PermissionEngine.engine_envelope`` 要的那个 callable。

    它**只能拒**：返回 ``None`` = 本格没有意见（不是引擎工具，或落在声明内），调用照旧走
    漏斗的其余部分（审批 / 阶梯 / 模式）；返回 :class:`EnvelopeVerdict` 一定是
    ``allowed=False``。漏斗侧的落地代码**不采纳** ``allowed=True`` 的返回值，所以一个写错
    方向的 resolver 不会变成新放行口。
    """

    engine_registry = registry or EngineEnvelopeRegistry()
    call_ledger = ledger if ledger is not None else EngineEnvelopeLedger()

    def resolver(
        tool_name: str, arguments: Mapping[str, Any], metadata: Any = None
    ) -> Optional[EnvelopeVerdict]:
        known = engine_registry.known_ids()
        if not known:
            return None
        engine_id = engine_id_for_call(tool_name, metadata, known=known)
        if not engine_id:
            return None
        permissions = engine_registry.permissions_for(engine_id)
        usage: Mapping[str, float] = {}
        if usage_for is not None:
            try:
                usage = usage_for(engine_id, str(tool_name), dict(arguments or {}))
            except Exception:  # noqa: BLE001 - a broken probe must not disable the gate
                usage = {}
        request = request_for_call(
            tool_name, dict(arguments or {}), metadata, engine_id=engine_id, usage=usage
        )
        return evaluate_request(permissions, request, ledger=call_ledger)

    return resolver


def ledger_path(state_path: Any = None) -> Path:
    """默认台账路径（state 目录下的 JSONL）。测试与证据都用 ``COWORKER_STATE_DIR`` 隔离。"""

    if state_path is not None:
        return Path(state_path) / ENVELOPE_LEDGER_FILENAME
    from ..secrets import state_dir

    return state_dir() / ENVELOPE_LEDGER_FILENAME


def envelope_status(
    registry: Optional[EngineEnvelopeRegistry] = None,
) -> list[dict[str, Any]]:
    """在册引擎的只读读数：谁声明了、声明合不合规、为什么不合规。呈现面直接读它。"""

    engine_registry = registry or EngineEnvelopeRegistry()
    out: list[dict[str, Any]] = []
    for engine_id, path_text in sorted(engine_registry.manifests().items()):
        permissions = engine_registry.permissions_for(engine_id)
        out.append(
            {
                "engineId": engine_id,
                "manifestPath": path_text,
                "envelopeOk": permissions.ok,
                "reason": permissions.reason,
                "detail": permissions.detail,
                "classes": sorted(permissions.classes),
                "enforcedBy": "kdna-work (host)",
                "notEnforced": list(NOT_ENFORCED),
            }
        )
    return out


__all__ = [
    "ENGINE_CALL_CHANNEL",
    "ENGINE_CALL_CLASS",
    "ENGINE_PERMISSION_CLASSES",
    "ENVELOPE_LEDGER_FILENAME",
    "NOT_ENFORCED",
    "PERMISSION_SCHEMA",
    "EngineCallRequest",
    "EngineClass",
    "EngineEnvelopeLedger",
    "EngineEnvelopeRegistry",
    "EnginePermissions",
    "EnvelopeVerdict",
    "R_CLASSES_MISSING",
    "R_CLASS_ALLOWED_TYPE",
    "R_CLASS_DISALLOWED",
    "R_CLASS_MISSING",
    "R_CLASS_SHAPE",
    "R_DECLARATION_CORRUPT",
    "R_DECLARATION_DEFAULT_POLICY",
    "R_DECLARATION_MISSING",
    "R_DECLARATION_NOT_OBJECT",
    "R_DECLARATION_SCHEMA",
    "R_DECLARATION_UNREADABLE",
    "R_LIMITS_EMPTY_ALLOWED",
    "R_LIMITS_SHAPE",
    "R_LIMITS_VALUE",
    "R_LIMIT_EXCEEDED",
    "R_SCOPE_BARE_HOST",
    "R_SCOPE_BARE_ORIGIN",
    "R_SCOPE_EMPTY_ALLOWED",
    "R_SCOPE_ENTRY_SHAPE",
    "R_SCOPE_FORBIDDEN_TOKEN",
    "R_SCOPE_TYPE",
    "R_SCOPE_WILDCARD",
    "R_TARGET_ABSENT",
    "R_TARGET_MALFORMED",
    "R_TARGET_OUT_OF_SCOPE",
    "R_UNKNOWN_CLASS",
    "check_limits",
    "engine_id_for_call",
    "envelope_status",
    "evaluate_engine_call",
    "evaluate_request",
    "host_risk_class",
    "ledger_path",
    "load_engine_permissions",
    "make_engine_envelope_resolver",
    "parse_engine_permissions",
    "request_for_call",
    "target_matches_scope",
]
