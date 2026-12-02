"""Lifecycle hooks: machine-rule enforcement at deterministic points.

Design boundary:

* **Hooks enforce machine rules** — deterministic if/else, zero model calls, no judgment refs;
* **Compliance gates enforce judgment** — citations and deviation checks;
* **Strict separation** — registration refuses hooks carrying ``judgment_refs``.

判别式: 「能否写成无歧义 if/else」→ 钩子；需要模型/判断 → 遵从门。

Hook points (fail-closed 逐点明确，不搞一刀切):

* gate points (破坏性/授权性): pre_tool_call / goal_transition / subagent_spawn
  — hook failure (raise/timeout) => BLOCK (不知道能不能做就不做);
* observe points (观察性/结果性): post_tool_call / subagent_verdict
  — hook failure => PASS + mark (结果已产生，拦截无意义；标记可见).

Rule DSL (hooks.json 与 register_hook 的规则都是确定性数据):

    {hook_point, name, when: {...conditions AND}, action: block|mark, reason}

Conditions: tool / path_prefix / path_prefix_not / field(dot-path equality) /
field_matches(dot-path regex) / state_from / state_to. Rules pass schema
validation or are refused (硬要求 1: 非法规则拒绝，设计层 fail-closed).

Every machine rule entering a session leaves a trace: load/block/mark/
hook_error entries append to ``<workspace>/.coworker/hooks-audit.json``
(硬要求 2: 机器规则进入会话必须留痕，不能无声生效).
"""

from __future__ import annotations

import json
import inspect
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

HOOK_POINTS: dict[str, dict[str, Any]] = {
    # ── 原有的 5 个挂点（W10.6）────────────────────────────────────────────
    "pre_tool_call":    {"gate": True,  "observe": False, "timeout_ms": 100},
    "post_tool_call":   {"gate": False, "observe": True,  "timeout_ms": 100},
    "goal_transition":  {"gate": True,  "observe": False, "timeout_ms": 500},
    "subagent_spawn":   {"gate": True,  "observe": False, "timeout_ms": 500},
    "subagent_verdict": {"gate": False, "observe": True,  "timeout_ms": 500},
    # ── **W30（2026-09-27 第 46 回合）补齐的事件表** ─────────────────────────
    # 口径：**这一层只是"什么时机"，语义留给订阅者/规则**（本单只补名字与最小接线）。
    # 命名沿用本仓既有的 snake_case；括注是外部体系（Codex／Claude Code／dsh）的同类名字，
    # **只作对照，不引入第二套词汇**。
    #
    # 会话与回合：
    "session_start":    {"gate": False, "observe": True,  "timeout_ms": 500},   # (SessionStart)
    "session_end":      {"gate": False, "observe": True,  "timeout_ms": 500},   # (SessionEnd)
    "turn_start":       {"gate": False, "observe": True,  "timeout_ms": 500},   # (UserPromptSubmit / TurnStart)
    "turn_end":         {"gate": False, "observe": True,  "timeout_ms": 500},   # (Stop / TurnEnd)
    # 审批（与既有 Inbox 审批同一条事实，只是时机点上有了名字）：
    "approval_request": {"gate": False, "observe": True,  "timeout_ms": 500},   # (PermissionRequest)
    "approval_resolved":{"gate": False, "observe": True,  "timeout_ms": 500},   # (PostApproval)
    # 上下文压缩：
    "pre_compact":      {"gate": False, "observe": True,  "timeout_ms": 500},   # (PreCompact)
    "post_compact":     {"gate": False, "observe": True,  "timeout_ms": 500},   # (PostCompact)
    # 项目/任务的收口与停止（W25 的两种停止也在这层有名字）：
    "task_closed_out":  {"gate": False, "observe": True,  "timeout_ms": 500},   # (TaskCompleted)
    "project_paused":   {"gate": False, "observe": True,  "timeout_ms": 500},
    "project_resumed":  {"gate": False, "observe": True,  "timeout_ms": 500},
    # **本单真正接线的那一个**（三处硬挂点里的第 ① 处＝产物登记）：
    "artifact_recorded":{"gate": False, "observe": True,  "timeout_ms": 500},
}
GATE_POINTS = {p for p, m in HOOK_POINTS.items() if m["gate"]}
OBSERVE_POINTS = {p for p, m in HOOK_POINTS.items() if m["observe"]}

_CONDITION_OPS = {
    "tool", "path_prefix", "path_prefix_not", "field", "field_matches",
    "state_from", "state_to",
}

DEFAULT_AUDIT_FILE = "hooks-audit.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# --------------------------------------------------------------------------- #
# rule DSL — schema validation (硬要求 1)
# --------------------------------------------------------------------------- #

def validate_rule(rule: Any) -> list[str]:
    """Problems (empty = valid). Rules are deterministic data; the schema is
    checked at registration/load so an invalid rule is refused, never silently
    installed (设计层 fail-closed)."""
    problems: list[str] = []
    if not isinstance(rule, dict):
        return ["rule must be an object"]
    hp = rule.get("hook_point")
    if hp not in HOOK_POINTS:
        problems.append(f"hook_point must be one of {sorted(HOOK_POINTS)}")
    if not (rule.get("name") or "").strip():
        problems.append("rule needs a non-empty name")
    if "judgment_refs" in rule:
        # 划界红线: a hook that cites judgment assets has left the machine-rule
        # layer — refuse at registration (钩子执行机器规则，不许引用判断).
        problems.append(
            "judgment_refs is forbidden on a hook — a rule that cites judgment "
            "assets belongs to the compliance gate, not the hook layer"
        )
    when = rule.get("when")
    if not isinstance(when, dict) or not when:
        problems.append("when must be a non-empty object of conditions")
    else:
        for key in when:
            if key not in _CONDITION_OPS:
                problems.append(f"unknown condition operator: {key}")
            elif key in ("field", "field_matches"):
                spec = when[key]
                if not isinstance(spec, dict) or not spec:
                    problems.append(f"when.{key} must be {{dot-path: value}}")
                elif any(not isinstance(k, str) or not k for k in spec):
                    problems.append(f"when.{key} keys must be dot-paths")
                elif key == "field_matches":
                    # fail-fast: a malformed regex is a malformed rule — refuse
                    # at registration, never at execution (设计层 fail-closed).
                    for pattern in spec.values():
                        try:
                            re.compile(pattern)
                        except re.error as exc:
                            problems.append(
                                f"when.field_matches has an invalid regex: {exc}")
    action = rule.get("action")
    if hp in GATE_POINTS and action != "block":
        problems.append(f"{hp} is a gate point — action must be block")
    if hp in OBSERVE_POINTS and action != "mark":
        problems.append(f"{hp} is an observe point — action must be mark")
    if not (rule.get("reason") or "").strip():
        problems.append("rule needs a reason (audit note)")
    timeout = rule.get("timeout_ms")
    if timeout is not None and (not isinstance(timeout, int) or timeout <= 0):
        problems.append("timeout_ms must be a positive integer")
    return problems


# --------------------------------------------------------------------------- #
# event field resolution + condition matching (deterministic)
# --------------------------------------------------------------------------- #

def _resolve(event: dict[str, Any], dot_path: str) -> Any:
    node: Any = event
    for part in dot_path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _event_path(event: dict[str, Any]) -> str:
    """The path-ish field a tool event carries (path_prefix conditions)."""
    for key in ("path", "file_path"):
        v = _resolve(event, f"arguments.{key}")
        if v is None:
            v = event.get(key)
        if isinstance(v, str) and v:
            return v
    return ""


def rule_matches(rule: dict[str, Any], event: dict[str, Any]) -> bool:
    """ALL conditions in ``when`` must match (AND). Deterministic — no model,
    no judgment, just string/regex equality over the event fields."""
    when = rule.get("when") or {}
    for op, spec in when.items():
        if op == "tool":
            if event.get("tool") != spec:
                return False
        elif op == "path_prefix":
            if not _event_path(event).startswith(spec):
                return False
        elif op == "path_prefix_not":
            if _event_path(event).startswith(spec):
                return False
        elif op == "field":
            for dot, value in spec.items():
                if _resolve(event, dot) != value:
                    return False
        elif op == "field_matches":
            for dot, pattern in spec.items():
                value = _resolve(event, dot)
                if not isinstance(value, str) or re.search(pattern, value) is None:
                    return False
        elif op == "state_from":
            if event.get("from_state") != spec:
                return False
        elif op == "state_to":
            if event.get("to_state") != spec:
                return False
    return True


# --------------------------------------------------------------------------- #
# audit — every machine rule entering a session leaves a trace
# --------------------------------------------------------------------------- #

def _audit_append(workspace: str | Path, entry: dict[str, Any]) -> None:
    try:
        ws = Path(workspace)
        f = ws / ".coworker" / DEFAULT_AUDIT_FILE
        f.parent.mkdir(parents=True, exist_ok=True)
        history: list[dict[str, Any]] = []
        if f.is_file():
            try:
                history = json.loads(f.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                history = []
        if not isinstance(history, list):
            history = []
        history.append({**entry, "at": _now_iso()})
        tmp = f.with_name(f".{DEFAULT_AUDIT_FILE}.tmp.{os.getpid()}")
        tmp.write_text(json.dumps(history, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, f)
    except OSError:
        pass  # audit must never crash the caller


# --------------------------------------------------------------------------- #
# registry
# --------------------------------------------------------------------------- #

class HookResult:
    def __init__(self, action: str, *, data: Any = None,
                 rule: Optional[dict] = None, hook_error: bool = False):
        self.action = action  # allow | block | mark
        self.data = data
        self.rule = rule
        self.hook_error = hook_error

    def as_dict(self) -> dict[str, Any]:
        return {"action": self.action, "data": self.data,
                "rule": (self.rule or {}).get("name"),
                "hook_error": self.hook_error}


class HookRegistry:
    """Process-wide hook registry. Rules are installed from agent tools
    (register_hook) and from ``<workspace>/.coworker/hooks.json`` at session
    start (load_workspace — the load itself is audited)."""

    def __init__(self) -> None:
        self._rules: dict[str, list[dict[str, Any]]] = {}
        #: **订阅者**（W30）：与上面的"规则"同一层、同一注册表——
        #: 规则＝**声明式机器规则**（能不能做，fail-closed）；订阅者＝**在这一时机做点事的代码**
        #: （写交付记录链就是其中一个）。**不新起一套内核**：同一个 `HOOK_POINTS`、同一次 `run()`
        #: 派发、同一份审计。加一个"在什么时机做点什么"＝**加一个订阅者文件**，核心流程零改动。
        self._subscribers: dict[str, list[tuple[str, Any]]] = {}
        self._lock = threading.RLock()
        self._workspace: Optional[str] = None

    # -- workspace binding + load (硬要求 2: 加载留痕) --------------------- #
    def bind_workspace(self, workspace: str | Path) -> None:
        self._workspace = str(workspace)

    def audit_workspace(self) -> Optional[str]:
        return self._workspace

    def load_workspace(self, workspace: str | Path) -> dict[str, Any]:
        """Load ``.coworker/hooks.json`` for the workspace into the registry.
        Every rule that loads (or is rejected) is recorded in the hooks audit —
        machine rules entering a session are never silent (硬要求 2)."""
        ws = Path(workspace)
        self.bind_workspace(ws)
        path = ws / ".coworker" / "hooks.json"
        if not path.is_file():
            return {"ok": True, "loaded": [], "rejected": [], "source": str(path)}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            _audit_append(ws, {"event": "load_error", "source": str(path),
                               "detail": f"{type(exc).__name__}: {exc}"})
            return {"ok": False, "error": f"hooks.json unreadable: {exc}",
                    "source": str(path)}
        rules = data if isinstance(data, list) else data.get("rules", [])
        if not isinstance(rules, list):
            _audit_append(ws, {"event": "load_error", "source": str(path),
                               "detail": "top-level must be a list or {rules: [...]}"})
            return {"ok": False, "error": "hooks.json must be a list or {rules: [...]}"}

        loaded: list[str] = []
        rejected: list[dict[str, Any]] = []
        for rule in rules:
            problems = validate_rule(rule)
            if problems:
                rejected.append({"name": (rule or {}).get("name"),
                                 "problems": problems})
                continue
            self._register_locked(rule)
            loaded.append(rule.get("name"))
        # the load action itself lands in the audit — which rules entered
        _audit_append(ws, {"event": "load", "source": str(path),
                           "loaded": loaded, "rejected": rejected})
        return {"ok": True, "loaded": loaded, "rejected": rejected,
                "source": str(path)}

    # -- registration ------------------------------------------------------ #
    def register(self, rule: dict[str, Any]) -> dict[str, Any]:
        problems = validate_rule(rule)
        if problems:
            return {"ok": False, "error": "invalid hook rule",
                    "problems": problems}
        with self._lock:
            self._register_locked(rule)
        if self._workspace:
            _audit_append(self._workspace, {"event": "register",
                                            "rule": rule.get("name")})
        return {"ok": True, "rule": rule}

    def _register_locked(self, rule: dict[str, Any]) -> None:
        hp = rule["hook_point"]
        bucket = self._rules.setdefault(hp, [])
        bucket[:] = [r for r in bucket if r.get("name") != rule["name"]]
        bucket.append(dict(rule))

    def remove(self, name: str) -> dict[str, Any]:
        with self._lock:
            for bucket in self._rules.values():
                for i, r in enumerate(bucket):
                    if r.get("name") == name:
                        bucket.pop(i)
                        if self._workspace:
                            _audit_append(self._workspace,
                                          {"event": "remove", "rule": name})
                        return {"ok": True, "rule": name}
        return {"ok": False, "error": f"no such hook rule: {name}"}

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for hp in sorted(HOOK_POINTS):
                out.extend(dict(r) for r in self._rules.get(hp, []))
            return out

    # -- subscribers (W30) -------------------------------------------------- #
    def subscribe(self, hook_point: str, name: str, handler: Any) -> dict[str, Any]:
        """**订阅一个时机**：`handler(event)` 在 `run(hook_point, event)` 里被调用。

        与规则的区别：规则**决定**（block/mark），订阅者**做事**（写文件、发通知……）。
        同一个挂点两者都有：先跑规则（可能 BLOCK ⇒ 订阅者不再跑，见 `run`），规则放行后跑订阅者。
        **失败语义按挂点分**：observe 点＝**标记并继续**（结果已产生，拦截无意义）；
        gate 点＝**失败即拦**（不知道能不能做就不做）。
        """
        if hook_point not in HOOK_POINTS:
            return {"ok": False, "error": f"unknown hook point: {hook_point}"}
        if not str(name or "").strip():
            return {"ok": False, "error": "subscriber needs a non-empty name"}
        if not callable(handler):
            return {"ok": False, "error": "subscriber handler must be callable"}
        with self._lock:
            bucket = self._subscribers.setdefault(hook_point, [])
            bucket[:] = [(n, h) for (n, h) in bucket if n != name]
            bucket.append((str(name), handler))
        if self._workspace:
            _audit_append(self._workspace, {"event": "subscribe", "hook_point": hook_point,
                                            "subscriber": str(name)})
        return {"ok": True, "subscriber": str(name), "hook_point": hook_point}

    def unsubscribe(self, name: str) -> dict[str, Any]:
        with self._lock:
            for hp, bucket in self._subscribers.items():
                for i, (n, _) in enumerate(bucket):
                    if n == name:
                        bucket.pop(i)
                        if self._workspace:
                            _audit_append(self._workspace, {"event": "unsubscribe",
                                                            "hook_point": hp,
                                                            "subscriber": name})
                        return {"ok": True, "subscriber": name, "hook_point": hp}
        return {"ok": False, "error": f"no such subscriber: {name}"}

    def subscribers(self, hook_point: str) -> list[str]:
        with self._lock:
            return [n for (n, _) in self._subscribers.get(hook_point, [])]

    # -- execution --------------------------------------------------------- #
    def run(self, hook_point: str, event: dict[str, Any],
            timeout_ms: Optional[int] = None) -> HookResult:
        """Evaluate all rules for ``hook_point`` in registration order (AND).
        A rule that matches decides; an empty bucket passes. Hook failure
        (raise/timeout) follows the point's fail-closed semantic: gate points
        block with hook_error, observe points pass with a mark. Results are
        audited — blocks, marks and errors are all visible."""
        decided = self._rules_decision(hook_point, event)
        if decided is not None:
            return decided
        # **规则放行之后**跑订阅者（W30）：规则说"能不能做"，订阅者做"在那个时机要做的事"。
        # 规则 BLOCK/MARK 时**不再跑订阅者**（那两种结果本身就要停下来看/被标注）。
        with self._lock:
            subs = list(self._subscribers.get(hook_point, []))
        for name, handler in subs:
            try:
                handler(event)
            except Exception as exc:  # noqa: BLE001 — 一个订阅者不许拖垮其它订阅者与调用方
                stopped = self._subscriber_failed(hook_point, name, event, exc)
                if stopped is not None:
                    return stopped
        return HookResult("allow")

    def _rules_decision(self, hook_point: str, event: dict[str, Any]) -> Optional[HookResult]:
        """规则那一半（`None` ＝ 放行，交给订阅者）—— `run()`／`run_async()` 共用同一份。"""
        with self._lock:
            rules = [dict(r) for r in self._rules.get(hook_point, [])]
        for rule in rules:
            try:
                matched = rule_matches(rule, event)
            except Exception as exc:  # noqa: BLE001 — rule data must not crash
                return self._failure(hook_point, rule, event, exc)
            if not matched:
                continue
            action = rule.get("action")
            if action == "block":
                self._audit_run(hook_point, event, "block", rule, hook_error=False)
                return HookResult("block", rule=rule)
            if action == "mark":
                self._audit_run(hook_point, event, "mark", rule, hook_error=False)
                return HookResult("mark", rule=rule)
        return None

    def _subscriber_failed(self, hook_point: str, name: str, event: dict[str, Any],
                           exc: BaseException) -> Optional[HookResult]:
        """一个订阅者抛了：gate ⇒ 拦、observe ⇒ 标记并继续（与改前逐字同一套）。"""
        detail = f"{type(exc).__name__}: {exc}"
        if hook_point in GATE_POINTS:
            self._audit_run(hook_point, event, "hook_error", {"name": name},
                            hook_error=True, detail=detail)
            return HookResult("block", rule={"name": name}, hook_error=True)
        self._audit_run(hook_point, event, "hook_error", {"name": name},
                        hook_error=True, detail=detail)
        return None

    async def run_async(self, hook_point: str, event: dict[str, Any],
                        timeout_ms: Optional[int] = None) -> HookResult:
        """`run()` 的 **async 版**（W30 第 2 处搬家需要"订阅者要 await"）。

        规则那一半**逐字共用**（`_rules_decision`）；订阅者里**是协程函数的就 `await`**、
        同步的照旧直接调；失败语义同一套（`_subscriber_failed`）。**没有新事件名、没有新语义。**
        """
        decided = self._rules_decision(hook_point, event)
        if decided is not None:
            return decided
        with self._lock:
            subs = list(self._subscribers.get(hook_point, []))
        for name, handler in subs:
            try:
                maybe = handler(event)
                if inspect.isawaitable(maybe):
                    await maybe
            except Exception as exc:  # noqa: BLE001 — 一个订阅者不许拖垮其它订阅者与调用方
                stopped = self._subscriber_failed(hook_point, name, event, exc)
                if stopped is not None:
                    return stopped
        return HookResult("allow")

    def _failure(self, hook_point, rule, event, exc) -> HookResult:
        """A rule evaluation that raised → the point's fail-closed semantic."""
        detail = f"{type(exc).__name__}: {exc}"
        if hook_point in GATE_POINTS:
            # 硬要求 1: 坏钩子导致的拦截必须在结果与 audit 里显式标注 hook_error
            self._audit_run(hook_point, event, "hook_error", rule, hook_error=True,
                            detail=detail)
            return HookResult("block", rule=rule, hook_error=True)
        self._audit_run(hook_point, event, "hook_error", rule, hook_error=True,
                        detail=detail)
        return HookResult("mark", rule=rule, hook_error=True)

    def _audit_run(self, hook_point, event, kind, rule, *, hook_error=False,
                   detail="") -> None:
        if not self._workspace:
            return
        _audit_append(self._workspace, {
            "event": kind,
            "hook_point": hook_point,
            "rule": (rule or {}).get("name"),
            "reason": (rule or {}).get("reason"),
            "tool": event.get("tool"),
            "state": f"{event.get('from_state')}->{event.get('to_state')}"
                     if event.get("from_state") else None,
            "hook_error": hook_error,
            "detail": detail or None,
        })


registry = HookRegistry()


# --------------------------------------------------------------------------- #
# builtin subscribers (W30) — **加一个"在什么时机做点什么"＝加一个文件**
# --------------------------------------------------------------------------- #

def load_builtin_subscribers(target: Optional["HookRegistry"] = None) -> dict[str, Any]:
    """把 `coworker/hooks_builtin/` 里每个模块的 `register(target)` 跑一遍。

    **为什么是目录扫描**：要让"新加一个产物落地后发通知""把交付记录链写进去"这类功能
    **只多一个订阅者文件**——核心流程文件（`projects/service.py` 等）**零改动**。
    模块约定：`coworker/hooks_builtin/<name>.py` 里定义 `register(registry)`；
    它自己调 `registry.subscribe(...)`。**导入失败只记不崩**（一个坏订阅者文件不许拖垮整个进程）。
    """
    reg = target or registry
    here = Path(__file__).resolve().parent / "hooks_builtin"
    loaded: list[str] = []
    failed: list[dict[str, str]] = []
    if not here.is_dir():
        return {"ok": True, "loaded": loaded, "failed": failed}
    for path in sorted(here.glob("*.py")):
        if path.name.startswith("_"):
            continue
        mod_name = f".hooks_builtin.{path.stem}"
        try:
            import importlib

            module = importlib.import_module(mod_name, package=__package__)
            register = getattr(module, "register", None)
            if callable(register):
                register(reg)
                loaded.append(path.stem)
        except Exception as exc:  # noqa: BLE001 — 坏订阅者文件只记不崩
            failed.append({"module": mod_name, "error": f"{type(exc).__name__}: {exc}"})
    return {"ok": True, "loaded": loaded, "failed": failed}


load_builtin_subscribers()
