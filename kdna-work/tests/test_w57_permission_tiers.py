"""W21 三档（第 57 回合，2026-09-27）：**后端语义 ＋ 自动放行记账 ＋ 只读清单读接口**。

Owner 的三档（顾问代决文）：**读＝自动**／**写＝自动限本任务（删除与改项目结构仍逐条）**／
**执行＝逐条（放手档＝自动（白名单内））**／**外发＝永远逐条不可覆盖**；
优先级链＝`红线 ＞ 项目档 ＞ 用户档 ＞ 员工档 ＞ 单次授权 ＞ 机器规则层`（**高者不许被低者放宽**）；
**自动化默认不得高于用户档**；**自动放行要记账**＋"本轮自动放行"只读清单。

**本件零界面**；档位**默认关**（不配＝今天的语义），所以既有断言一格不动。
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from coworker.engine import ApprovalOutcome
from coworker.permission_tiers import (
    CAPABILITIES,
    CAPABILITY_MATRIX,
    Tier,
    TierRefused,
    capability_of,
    resolve_effective_tier,
    tier_auto_allowed,
    tightest,
    write_auto_allow,
)
from coworker.permissions import Mode
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import create_app
from coworker.server.manager import SessionManager


class ScriptedProvider(ProviderClient):
    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, **kwargs):
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


class _Approver:
    def __init__(self):
        self.asks: list[dict] = []

    async def __call__(self, request):
        self.asks.append({"tool": request.tool_name, "reason": request.reason})
        return ApprovalOutcome.ONCE


# -- ① 三档的能力矩阵（Owner 那张表，逐字） --------------------------------------------


def test_the_matrix_is_owner_table():
    assert CAPABILITIES == ("read", "write", "exec", "egress")
    assert CAPABILITY_MATRIX[Tier.CONSERVATIVE] == {
        "read": "auto", "write": "ask", "exec": "ask", "egress": "ask"}
    assert CAPABILITY_MATRIX[Tier.DEFAULT] == {
        "read": "auto", "write": "auto", "exec": "ask+same", "egress": "ask"}
    assert CAPABILITY_MATRIX[Tier.RELAXED] == {
        "read": "auto", "write": "auto", "exec": "auto", "egress": "ask"}


@pytest.mark.parametrize("capability", list(CAPABILITIES))
@pytest.mark.parametrize("tier", list(Tier))
def test_the_matrix_columns_are_owner_verbatim(tier, capability):
    """矩阵逐格：读＝三档都自动；写＝保守档仍问、其余自动；执行＝只有放手档"自动（白名单内）"；
    外发＝三档都问。"""
    auto = tier_auto_allowed(capability, tier)
    expected = {
        "read": True,
        "write": tier is not Tier.CONSERVATIVE,
        "exec": tier is Tier.RELAXED,
        "egress": False,
    }[capability]
    assert auto is expected, (tier, capability)


@pytest.mark.parametrize("capability", ["read", "exec", "egress"])
def test_the_engine_side_auto_path_only_covers_write(capability):
    """**本单落到引擎上的只有"写"那一格**：读本来就不问、执行/外发不受档位影响
    （执行靠既有白名单那条路；外发是红线）。"""
    for tool, args in (("read_file", {"path": "a"}), ("run_shell", {"command": "ls"}),
                       ("web_fetch", {"url": "https://x"})):
        if capability_of(tool, args, None) == capability:
            assert write_auto_allow(tool, args, None, Tier.RELAXED) is None, tool


def test_the_capability_of_a_call_uses_the_existing_risk_classes():
    assert capability_of("read_file", {"path": "a"}, None) == "read"
    assert capability_of("write_file", {"path": "a"}, None) == "write"
    assert capability_of("run_shell", {"command": "ls"}, None) == "exec"
    assert capability_of("web_fetch", {"url": "https://x"}, None) == "egress"
    assert capability_of("run_shell", {"command": "curl https://x"}, None) == "egress"


# -- ② 优先级链（下位不许放宽上位） ------------------------------------------------------


def test_a_tighter_lower_level_wins_and_a_looser_one_is_refused():
    assert resolve_effective_tier(
        user=Tier.DEFAULT, project=Tier.CONSERVATIVE) is Tier.CONSERVATIVE
    assert resolve_effective_tier(
        user=Tier.RELAXED, project=Tier.DEFAULT, employee=Tier.CONSERVATIVE
    ) is Tier.CONSERVATIVE
    assert tightest([Tier.RELAXED, None, Tier.CONSERVATIVE]) is Tier.CONSERVATIVE
    assert tightest([]) is None


@pytest.mark.parametrize("kwargs,code", [
    (dict(user=Tier.CONSERVATIVE, project=Tier.DEFAULT), "project_cannot_exceed_user"),
    (dict(user=Tier.DEFAULT, project=Tier.RELAXED), "project_cannot_exceed_user"),
    (dict(user=Tier.CONSERVATIVE, project=Tier.CONSERVATIVE, employee=Tier.DEFAULT),
     "employee_cannot_exceed_project"),
    # **负向 B**：自动化档位高于用户档 ⇒ 拒
    (dict(user=Tier.CONSERVATIVE, automation=Tier.RELAXED), "automation_cannot_exceed_user"),
    (dict(user=Tier.DEFAULT, project=Tier.DEFAULT, automation=Tier.RELAXED),
     "automation_cannot_exceed_user"),
])
def test_negative_b_a_lower_level_may_never_loosen(kwargs, code):
    with pytest.raises(TierRefused) as excinfo:
        resolve_effective_tier(**kwargs)
    assert excinfo.value.code == code


def test_automation_may_only_tighten():
    assert resolve_effective_tier(
        user=Tier.DEFAULT, automation=Tier.CONSERVATIVE) is Tier.CONSERVATIVE
    assert resolve_effective_tier(
        user=Tier.RELAXED, automation=Tier.RELAXED) is Tier.RELAXED


def test_an_unknown_tier_name_is_refused_not_guessed():
    with pytest.raises(TierRefused) as excinfo:
        resolve_effective_tier(user="yolo")
    assert excinfo.value.code == "unknown_tier"


# -- ③ 负向 A／C：红线与外发、删除与改项目结构 ------------------------------------------


@pytest.mark.parametrize("tier", list(Tier))
def test_negative_a_egress_is_never_auto_in_any_tier(tier):
    for tool, args in (("web_fetch", {"url": "https://x"}),
                       ("send_message", {"target": "telegram:555"}),
                       ("run_shell", {"command": "curl https://x"})):
        assert write_auto_allow(tool, args, None, tier) is None, (tier, tool)
    assert tier_auto_allowed("egress", tier) is False


@pytest.mark.parametrize("tier", list(Tier))
def test_negative_c_delete_and_project_structure_are_never_auto(tier):
    # 删除：打补丁那两个工具可能删内容 ⇒ 不进自动
    for tool in ("apply_patch", "apply_unified_diff", "delete_file", "remove_file"):
        assert write_auto_allow(tool, {"path": "a"}, None, tier) is None, (tier, tool)
    # 改项目结构：具名两个工具（漏斗里更早也拦）
    for tool in ("delegate_project_task", "continue_project_task"):
        assert write_auto_allow(tool, {"title": "x"}, None, tier) is None, (tier, tool)
    # 能自动的写类只有"只改内容"的两个
    assert write_auto_allow("write_file", {"path": "a"}, None, Tier.RELAXED) is not None
    assert write_auto_allow("replace_in_file", {"path": "a"}, None, Tier.RELAXED) is not None


# -- ④ 装到引擎上：真实回合 + 记账 + 只读清单 -------------------------------------------


def _engine(tmp_path, monkeypatch, tier="", *, approver, steps):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    mgr = SessionManager(
        workspace=tmp_path, data_dir=tmp_path / "state", provider=ScriptedProvider()
    )
    engine = mgr.get_engine("s", workspace=str(tmp_path), agent="cowork", approver=approver)
    engine.compaction_settings = lambda: {"enabled": False}
    if tier:
        assert engine.set_permission_tier(tier)
    engine.provider = ScriptedProvider(steps)
    return mgr, engine


def _write_turn():
    return [
        AssistantTurn(tool_calls=[ToolCall("c1", "write_file",
                                           {"path": "notes.md", "content": "hi"})],
                      finish_reason="tool_calls"),
        AssistantTurn(text="done"),
    ]


def _run(engine):
    async def scenario():
        return [event async for event in engine.run("write it")]

    return asyncio.run(scenario())


def test_tier_unset_keeps_todays_semantics(tmp_path, monkeypatch):
    """**默认关**：不配档位 ⇒ 写还是问一次（既有行为一格不动）。"""
    approver = _Approver()
    _mgr, engine = _engine(tmp_path, monkeypatch, approver=approver, steps=_write_turn())
    _run(engine)
    assert [a["tool"] for a in approver.asks] == ["write_file"], approver.asks
    assert (tmp_path / "notes.md").read_text(encoding="utf-8") == "hi"


def test_default_tier_makes_the_write_automatic_and_ledgers_it(tmp_path, monkeypatch):
    """默认档：写＝自动；**并且留账**（动作／哪一类／哪一档／依据／时间），只读清单能读出来。"""
    approver = _Approver()
    mgr, engine = _engine(tmp_path, monkeypatch, tier="default",
                          approver=approver, steps=_write_turn())
    _run(engine)
    assert approver.asks == [], approver.asks
    assert (tmp_path / "notes.md").read_text(encoding="utf-8") == "hi"
    # **只读清单**（真实读数，走真实审计落库）：面板要的那四件逐条对得上。
    ledger = mgr.auto_allow_ledger(session_id="s")
    assert len(ledger) == 1, ledger
    entry = ledger[0]
    assert entry["action"] == "write_file" and entry["capability"] == "write"
    assert entry["tier"] == "default" and entry["basis"] == "write_auto_in_task"
    assert entry["target"] == "notes.md" and entry["ts"]


def test_the_read_only_route_serves_the_ledger(tmp_path, monkeypatch):
    """只读**读接口**：`GET /v1/audit/auto-allows`（本件不画界面，面板下一件直接用）。"""
    approver = _Approver()
    mgr, engine = _engine(tmp_path, monkeypatch, tier="relaxed",
                          approver=approver, steps=_write_turn())
    _run(engine)
    with TestClient(create_app(mgr)) as client:
        payload = client.get("/v1/audit/auto-allows", params={"session_id": "s"}).json()
    assert "allowed" in payload
    assert [row["action"] for row in payload["allowed"]] == ["write_file"]
    assert payload["allowed"][0]["tier"] == "relaxed"


def test_conservative_tier_still_asks(tmp_path, monkeypatch):
    """保守档：写**照旧逐条**（三档里只有默认/放手把写放松）。"""
    approver = _Approver()
    _mgr, engine = _engine(tmp_path, monkeypatch, tier="conservative",
                           approver=approver, steps=_write_turn())
    _run(engine)
    assert [a["tool"] for a in approver.asks] == ["write_file"], approver.asks


def test_a_tier_never_touches_an_egress_call(tmp_path, monkeypatch):
    """**负向 A 的端到端**：档位开着，外发也照旧逐条（红线一格不动）。"""
    class _OutboundMeta:
        category = ""
        metadata: dict = {}
        requires_approval = True

    approver = _Approver()
    steps = [
        AssistantTurn(tool_calls=[ToolCall("c1", "send_message",
                                           {"target": "telegram:555", "text": "hi"})],
                      finish_reason="tool_calls"),
        AssistantTurn(text="done"),
    ]
    _mgr, engine = _engine(tmp_path, monkeypatch, tier="relaxed",
                           approver=approver, steps=steps)
    if engine.registry.get("send_message") is None:
        def send_message(target="", text=""):  # noqa: ARG001 — 桩只用来观察"有没有被问"
            return {"ok": True}

        send_message.__name__ = "send_message"
        engine.registry.register(
            send_message, metadata=_OutboundMeta(),
            schema={"type": "function", "function": {"name": "send_message", "parameters": {
                "type": "object", "properties": {"target": {"type": "string"},
                                                 "text": {"type": "string"}}}}},
        )
    _run(engine)
    assert [a["tool"] for a in approver.asks] == ["send_message"], approver.asks
