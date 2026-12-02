"""W30 第三格（第 75 回合）：**审批前／审批后接上事件层**（`approval_request` / `approval_resolved`）。

**改前读数（逐字）**：两个名字**早在** `coworker/hooks.py:60-61`
（`{"gate": False, "observe": True, "timeout_ms": 500}`），但 `coworker/` 里**一处都没有 emit**
（`grep -rn "approval_request\\|approval_resolved" --include=*.py coworker` 只命中 `hooks.py` 自己），
`hooks_builtin/` 只有两个订阅者（`artifact-chain`／`project-chain`，都不是这两点）。
⇒ **缺的是 emit 点**（不是名字、不是订阅者）。

本件补三处 emit（`engine._authorize`：审批前一次、审批后两支各一次），**只补位置、不搬行为**；
本文件钉三件读数 ＋ 两条负向：
  ① 新订阅者 ⇒ **只多一个文件**（本文件）＝**核心流程零改动**（判定/审计/事件流逐字不变）；
  ② 去掉订阅者 ⇒ **通知消失，而原链仍在跑**（审批照走、文件照写、审计行照留）；
  ③ 行为等价 ⇒ **记录键完全相同**（带订阅者 vs 不带订阅者，审计行的键与值逐字相同）。
  负向：带 `judgment_refs` 的钩子在**这两个新点上也必须被拒**（它们确实过 `validate_rule`）。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from coworker.engine import ApprovalOutcome, TurnEngine
from coworker.hooks import HOOK_POINTS, HookRegistry, load_builtin_subscribers, validate_rule
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager
from coworker.tools import ToolRegistry

APPROVAL_POINTS = ("approval_request", "approval_resolved")
#: 审批前后**两支**的公开面（逐字）——读数 ③ 就比这组键。
PAYLOAD_KEYS_REQUEST = ("arguments", "category", "reason", "tool", "tool_call_id")
PAYLOAD_KEYS_RESOLVED = ("approval", "arguments", "reason", "status", "tool", "tool_call_id")


class ScriptedProvider(ProviderClient):
    def __init__(self, turns=()):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


class _Approver:
    """记下"被问了什么"，并回一个固定答案。"""

    def __init__(self, outcome=ApprovalOutcome.ONCE):
        self.asks: list[str] = []
        self._outcome = outcome

    async def __call__(self, request):
        self.asks.append(request.tool_name)
        return self._outcome


class _Probe:
    """一个订阅者（**只多这一个 class、不新增任何产品文件**）。"""

    def __init__(self):
        self.events: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, point: str):
        def handler(event: dict[str, Any]) -> None:
            self.events.append((point, dict(event)))

        return handler


def _write_turn():
    """一次需要审批的写入（默认档：写文件要问）。"""

    return [
        AssistantTurn(
            tool_calls=[ToolCall("c1", "write_file", {"path": "notes.md", "content": "hi"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="done", finish_reason="stop"),
    ]


def _engine(
    tmp_path,
    *,
    outcome=ApprovalOutcome.ONCE,
    registry: HookRegistry | None = None,
    state_name: str = "state",
):
    manager = SessionManager(
        workspace=tmp_path, data_dir=tmp_path / state_name, provider=ScriptedProvider()
    )
    approver = _Approver(outcome)
    engine = manager.get_engine(
        "s", workspace=str(tmp_path), agent="cowork", approver=approver
    )
    engine.compaction_settings = lambda: {"enabled": False}
    engine.provider = ScriptedProvider(_write_turn())
    if registry is not None:
        engine.hook_registry = registry
    return manager, engine, approver


def _run(engine) -> tuple[list[Any], list[dict[str, Any]]]:
    audit: list[dict[str, Any]] = []
    engine.audit_sink = audit.append

    async def scenario():
        return [event async for event in engine.run("write it")]

    return asyncio.run(scenario()), audit


def _rows(audit: list[dict[str, Any]], stage: str) -> list[dict[str, Any]]:
    return [row for row in audit if row.get("stage") == stage]


# ── ⓪ 改前读数（名字早在、emit 点缺、没有内置订阅者） ──────────────────────────────


def test_the_two_names_were_already_declared_and_have_no_builtin_subscriber():
    """名字早在（逐字）＋ **内置订阅者里没有这两点**（＝本件补的是"位置"，不是"为新而新"）。"""

    for point in APPROVAL_POINTS:
        assert point in HOOK_POINTS
        assert HOOK_POINTS[point] == {"gate": False, "observe": True, "timeout_ms": 500}
    reg = HookRegistry()
    load_builtin_subscribers(reg)
    assert reg.subscribers("approval_request") == []
    assert reg.subscribers("approval_resolved") == []
    # 既有两个订阅者照旧在位（本件没碰它们）。
    assert reg.subscribers("artifact_recorded") == ["artifact-chain"]
    assert reg.subscribers("task_closed_out") == ["project-chain"]


# ── ① 真的 emit 了一次（证据）＋ 只多一个文件 ────────────────────────────────────


def test_negative_a_when_the_subscriber_is_removed_the_notification_disappears_but_the_chain_runs(
    tmp_path,
):
    """**负向 A**：没有订阅者 ⇒ **通知消失**（没人收到），**而原链仍在跑**
    （审批照走、文件照写、审计行照留）——证明"通知"真在事件层上，不是硬编码。"""

    reg = HookRegistry()          # 一个订阅者都没有
    _manager, engine, approver = _engine(tmp_path, registry=reg)
    _events, audit = _run(engine)

    assert approver.asks == ["write_file"]                        # 人还是被问了
    assert (tmp_path / "notes.md").read_text(encoding="utf-8") == "hi"   # 活还是干了
    assert _rows(audit, "approval_requested") and _rows(audit, "approval_resolved")
    assert reg.subscribers("approval_request") == []              # 没人订阅 ⇒ **通知无处可去**

    # 挂一个探针 ⇒ 同一件事**现在有人收到**（＝通知真的经过事件层）。
    probe = _Probe()
    reg.subscribe("approval_request", "probe", probe("approval_request"))
    reg.subscribe("approval_resolved", "probe", probe("approval_resolved"))
    tmp_path2 = tmp_path / "again"
    tmp_path2.mkdir()
    _manager2, engine2, _approver2 = _engine(tmp_path2, registry=reg)
    _run(engine2)
    assert [point for point, _ in probe.events] == ["approval_request", "approval_resolved"]


def test_the_approval_events_fire_once_each_with_the_declared_payload(tmp_path):
    """**"真的 emit 了一次"的证据**：探针**逐字**收到两条事件，键与顺序都对。"""

    reg = HookRegistry()
    probe = _Probe()
    reg.subscribe("approval_request", "probe", probe("approval_request"))
    reg.subscribe("approval_resolved", "probe", probe("approval_resolved"))
    _manager, engine, approver = _engine(tmp_path, registry=reg)
    _events, audit = _run(engine)

    assert [point for point, _ in probe.events] == ["approval_request", "approval_resolved"]
    request = dict(probe.events[0][1])
    resolved = dict(probe.events[1][1])
    assert tuple(sorted(request)) == PAYLOAD_KEYS_REQUEST
    assert tuple(sorted(resolved)) == PAYLOAD_KEYS_RESOLVED
    assert request["tool"] == "write_file" and request["tool_call_id"] == "c1"
    assert request["category"] == "filesystem"     # 工具自述里的 category（既有的那一格）
    assert resolved["status"] == "approved" and resolved["approval"] == ApprovalOutcome.ONCE.value

    # **核心流程零改动**：审批照走、活照干、审计行照留（事件层是**旁挂**）。
    assert approver.asks == ["write_file"]
    assert (tmp_path / "notes.md").read_text(encoding="utf-8") == "hi"
    assert len(_rows(audit, "approval_requested")) == 1
    assert len(_rows(audit, "approval_resolved")) == 1


def test_the_core_file_only_gained_the_emit_points():
    """**"只补位置"的结构证据**：`engine.py` 里新增的只是那三处 emit，审批漏斗那一行**逐字还在**。"""

    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[1] / "coworker" / "engine.py"
    ).read_text(encoding="utf-8")
    assert src.count('"approval_request", tool_call') == 1
    assert src.count('"approval_resolved", tool_call') == 2             # 通过／拒绝两支各一次
    assert "outcome = await self._interruptible(" in src               # 审批漏斗没动
    assert 'stage="approval_requested"' in src and 'stage="approval_resolved"' in src


# ── ② 负向：带 judgment_refs 的钩子在这两个新点上照旧被拒 ─────────────────────────


@pytest.mark.parametrize("point", APPROVAL_POINTS)
def test_negative_b_judgment_refs_is_refused_on_the_approval_points(point):
    """**负向 B**：这两个新点确实过 `validate_rule` ⇒ 带 `judgment_refs` 的钩子**必须被拒**。"""

    rule = {"name": "bad", "hook_point": point, "action": "mark",
            "judgment_refs": ["asset-1"]}
    problems = validate_rule(rule)
    assert problems, "带 judgment_refs 的钩子必须被拒"
    assert any("judgment_refs is forbidden on a hook" in str(p) for p in problems), problems
    reg = HookRegistry()
    assert reg.register(rule)["ok"] is False


# ── ③ 行为等价：记录键完全相同（带订阅者 vs 不带） ───────────────────────────────


#: 唯一"两次跑必然不同"的字段（时间戳）；**其它每一个值都逐字比**（同一个工作区跑两次）。
#: **按名字排除**的环境字段（它们与"这次审批发生了什么"无关）：`at`＝时间；
#: `workspace`／`result_preview`＝**嵌绝对路径与"这台机器上以前见过几次写"**的环境事实。
#: **键仍然逐个比**（下面 `keys` 那一半不过滤）——这正是"记录键完全相同"。
_ENV_KEYS = ("at", "workspace", "result_preview")


def _fingerprint(rows: list[dict[str, Any]]) -> list[tuple[tuple[str, ...], tuple]]:
    """审计行的**指纹**：`(键序列, 值序列)`——**键逐字**（含环境字段）、值只比与本次审批有关的那些。"""

    out = []
    for row in rows:
        keys = tuple(sorted(row))
        values = tuple(str(row[k]) for k in keys if k not in _ENV_KEYS)
        out.append((keys, values))
    return out


def test_behavior_equivalence_the_audit_record_keys_are_identical(tmp_path):
    """**行为等价**：同一件审批，**带订阅者**与**不带订阅者**跑出来，审计行**键与值逐字相同**。"""

    # 两个**工作区各自干净**跑一次（同一件活、同一份输入）——这样两边的"以前见过什么"也相同。
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    _m1, engine_plain, _a1 = _engine(plain_dir)
    events_plain, audit_plain = _run(engine_plain)

    reg = HookRegistry()
    probe = _Probe()
    reg.subscribe("approval_request", "probe", probe("approval_request"))
    reg.subscribe("approval_resolved", "probe", probe("approval_resolved"))
    probed_dir = tmp_path / "probed"
    probed_dir.mkdir()
    _m2, engine_probed, _a2 = _engine(probed_dir, registry=reg)
    events_probed, audit_probed = _run(engine_probed)

    # **记录键完全相同**：同一 stage 的审计行，键序列与值序列**逐字相同**。
    plain_fp = _fingerprint(audit_plain)
    probed_fp = _fingerprint(audit_probed)
    assert plain_fp == probed_fp, (plain_fp, probed_fp)
    # 被"按名字排除"的环境字段**只能是这三个**——将来多出来一个，这条会红（不许悄悄放过新字段）。
    all_keys = {key for row in audit_plain for key in row}
    compared = {key for key in all_keys if key not in _ENV_KEYS}
    assert (all_keys - compared) <= set(_ENV_KEYS)
    assert all_keys - compared == {"workspace", "result_preview"}   # `at` 由审计存储补，不在 sink 里
    assert len(compared) >= 6                                        # 比对**不是空的**
    # 逐字给出那一组键（读数用）：审批前／后各一条。
    requested_keys = _fingerprint(_rows(audit_plain, "approval_requested"))[0][0]
    resolved_keys = _fingerprint(_rows(audit_plain, "approval_resolved"))[0][0]
    assert set(requested_keys) >= {"stage", "tool", "reason", "arguments"}
    assert set(resolved_keys) >= {"stage", "tool", "status", "approval"}
    # 逐字给键（读数）：审批前 6 键 / 审批后 7 键（多一个 `approval`）。
    assert len(requested_keys) == len(resolved_keys) - 1
    # 事件流也等价（旁挂不改任何一条事件）。
    assert [e.type for e in events_plain] == [e.type for e in events_probed]
    # **旁挂没有副作用**：两次都只写了一份 notes.md，探针也只收到它该收的。
    assert (plain_dir / "notes.md").read_text(encoding="utf-8") == "hi"
    assert (probed_dir / "notes.md").read_text(encoding="utf-8") == "hi"
    assert probe.events, "探针必须真的收到过事件（否则这条对照没有意义）"
