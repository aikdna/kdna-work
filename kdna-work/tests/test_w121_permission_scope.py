"""**一次授权（always）的作用域**：交互＝**会话级**，运行／自动化＝**任务级**（第 121 回合，2026-09-28）。

**只加测试与证据，⛔ 不改权限语义。** 本文件回答指挥那一问：
* **W21 §2-⑤（权威原文）**：**"单次授权（用户点"允许"）：作用域＝本任务；任务收口即失效
  （不跨任务、不跨项目、不跨会话）"**（`owner-decisions-20260925-permission-tiers-20260927.md` §2）。

**实测（读实现 ＋ 脚本）**：
* **交互会话**：卡片上那枚 **"Always allow"（`always_tool`／`always_command`）是"for this session"**
  （`ApprovalCard.tsx:392` 的 title 逐字）⇒ 落在 **`PermissionEngine.session_allow_tools`／
  `session_allow_commands`**（`permissions.py:199-201`）＝**会话级**、**工具级（无 target 绑定）**、
  本会话内**跨轮／跨"下一件活"都在**、只在显式 revoke 时清（`manager.py:2140`）。
* **运行／自动化任务**：那枚 **"Allow every time"（`always_task`）**只在 **run 上下文**出现
  （`ApprovalCard.tsx:361` `offerStanding = !!(runTask && item.standingTarget)`）⇒ 落
  **`task_rules`**（tool→target 绑定）＝**任务级**；且 `mint_task_rule` 对**非 run 会话直接返回 False**
  （`manager.py:4509-4512` `task_for_run_session(...) is None ⇒ False`）。

⇒ **结论：实现是"会话级"（交互）＋"任务级"（运行）。** 运行那半与 W21 §2-⑤**逐字命中**；
交互那半，**产品把单位定成"会话"**，而**交互会话里今天没有比"会话"更细的任务对象**。
**⚠️ 若指挥要求交互也按更细的"任务"收口 ⇒ 存在口径差**（同一会话里"换一件活"仍被继续放行）；
详见本件 WORKLOG 的"冲突＋最小改动面"。**下面第 2 条只记录现状，不代表规范。**

无网络、无模型、无界面。
"""

from __future__ import annotations

import pytest

from coworker.permissions import PermissionEngine, Mode, standing_rule_candidate
from coworker.permission_tiers import Tier, tier_auto_allowed
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server import SessionManager


class OfflineProvider(ProviderClient):
    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, **kwargs):  # pragma: no cover — 本件不该走到模型
        if self.turns:
            return self.turns.pop(0)
        return AssistantTurn(text="", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


class _Meta:
    def __init__(self, category="", requires_approval=False, metadata=None):
        self.category = category
        self.requires_approval = requires_approval
        self.metadata = metadata or {}


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    return SessionManager(
        workspace=tmp_path, data_dir=tmp_path / "sessions", provider=OfflineProvider()
    )


# ── (i) 先量：一次授权的实际作用域 ───────────────────────────────────────────────


def test_read_interactive_always_is_session_scope_and_tool_wide(manager):
    """**交互 = 会话级**：`always_tool` 落 `session_allow_tools`；`task_rules` 空；**工具级无 target 绑定**。"""
    eng = manager.get_engine("s")
    assert eng.permissions.allow_tool_for_session("write_file") is True
    assert eng.permissions.session_allow_tools == {"write_file"}
    assert eng.permissions.task_rules == {}, "交互会话不落 task 规则"
    # **工具级**：规则里只有工具名，**没有 target**（写哪个文件都算数）。
    assert eng.permissions.session_allow_commands == set()


def test_read_task_scope_only_exists_for_run_sessions(manager):
    """**任务级只属于运行／自动化**：`mint_task_rule` 对**交互会话直接返回 False**（没有 task）。"""
    assert manager.mint_task_rule("s", "send_message", {"target": "x"}, None) is False


def test_read_w21_tier_auto_allow_is_basis_in_task():
    """**W21 档位那条自动放行**明写"**限本任务**"（`basis="write_auto_in_task"`）——
    与"写＝自动（限本任务）"逐字对上；**外发那一列永远 False**（红线）。"""
    assert tier_auto_allowed("write", Tier.DEFAULT) is True
    assert tier_auto_allowed("egress", Tier.DEFAULT) is False
    assert tier_auto_allowed("egress", Tier.RELAXED) is False


# ── (ii) ⚠️ 冲突那一格（只记录现状，待裁）────────────────────────────────────────


def test_measurement_interactive_grant_spans_a_second_task_in_the_same_session(manager, tmp_path):
    """**⚠️ 现状≠W21 §2-⑤ 的字面，待指挥裁；本测试只记录现状，不许读成规范。**

    W21 §2-⑤ 要求"作用域＝**本任务**、**不跨任务**"。实测交互会话里，`always_tool` 是**会话级
    且工具级（无 target 绑定）**：**同一会话里"换一件活"（写另一个目标文件）仍被继续放行**
    ⇒ **比"本任务"宽**（只用会话/项目边界收口，没有更细的任务边界）。
    """
    eng = manager.get_engine("s")
    assert eng.permissions.allow_tool_for_session("write_file") is True
    # 第一件活
    d1 = eng.permissions.evaluate(
        "write_file", {"path": str(tmp_path / "task_a.txt"), "content": "a"}, _Meta(category="file")
    )
    assert d1.allowed and not d1.needs_user
    # 同一会话里的"下一件活"（另一个目标）——**仍然被放行**（会话级、工具级）。
    d2 = eng.permissions.evaluate(
        "write_file", {"path": str(tmp_path / "task_b.txt"), "content": "b"}, _Meta(category="file")
    )
    assert d2.allowed and not d2.needs_user, "现状：同一会话里换一件活仍被放行（会话级）"


def test_task_rule_is_target_bound_unlike_the_session_grant(tmp_path):
    """对照：**任务级**那条是 **tool→target 绑定**的（`standing_rule_candidate` 要求有 target）——
    这正是它比会话级那条**窄**的地方；两条不是同一种强度。"""
    ext = _Meta(requires_approval=True)  # external 类（连接器工具自己声明要批准）
    assert standing_rule_candidate("send_message", {"target": "acct-1"}, ext) == "acct-1"
    assert standing_rule_candidate("send_message", {}, ext) is None  # 没 target ⇒ 不具资格
    # 会话级那条**不认 target**：同一条授权覆盖该工具的**任意**调用（在上表已由 d1/d2 证）。
