"""W28 前置的那条红线负向验收（第 119 回合，2026-09-28）——**"always／一次授权"的作用域＝本会话（本任务）**。

顾问点名要的负向（逐字）：**"先 always 批准某工具，再换项目／新会话，同类敏感动作仍必须回到逐条问"**。
本文件**只加测试与证据，不改任何权限语义**；判据只认既有机制：

* "always" 存在 **`PermissionEngine.session_allow_tools` / `session_allow_commands`**（会话级状态）；
* 管理器里引擎**按会话 id 各一份**（`SessionManager._engines[session_id]`，见 `server/manager.py`）
  ⇒ **换项目／新会话就是另一个会话对象** ⇒ **看不到那条 always**；
* 外发类（`egress`／`external`）**连记都不记**（W28 红线①；本文件另给一份就地复核，并指明专测在
  `test_w28_outbound_redlines.py`）；
* **红线＞项目＞用户／员工＞一次授权**：漏斗里更高优先级的那几格**更早 return**，
  它们**都排在 `session_allow_*` 这一格之前**（逐格位置见 `permissions.py::_decide`／`evaluate`）
  ⇒ **一次授权盖不住它们**。这不是文档承诺——下面每条都用 `evaluate()` 的**返回值**钉住。

无网络、无模型、无界面。
"""

from __future__ import annotations

import pytest

from coworker.permissions import (
    OUTBOUND_NO_STANDING_REASON,
    PermissionEngine,
    Mode,
)
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server import SessionManager


class OfflineProvider(ProviderClient):
    """没有模型调用 —— 这些判据全在权限层，离线可复算。"""

    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, **kwargs):  # pragma: no cover — 本件不该走到模型
        if self.turns:
            return self.turns.pop(0)
        return AssistantTurn(text="", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


class _Meta:
    """权限引擎读的那一小片工具元数据。"""

    def __init__(self, category="", requires_approval=False, metadata=None):
        self.category = category
        self.requires_approval = requires_approval
        self.metadata = metadata or {}


def _write_call(tmp_path, name="write_file"):
    return name, {"path": str(tmp_path / "a.txt"), "content": "x"}, _Meta(category="file")


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    return SessionManager(
        workspace=tmp_path, data_dir=tmp_path / "sessions", provider=OfflineProvider()
    )


# ── (i) 先量：always 今天存在哪、作用域到哪 ──────────────────────────────────────


def test_read_always_lives_on_the_session_engine_and_is_session_scoped(manager):
    """"always" 这格状态的**存放位置**与**作用域**：会话级，随会话对象生灭。

    读数（逐字）：引擎按会话 id 各一份；在会话 `one` 记一条 always ⇒ **只有 `one` 那台引擎**看得到，
    另开一个会话 `two`（＝新会话／新项目里的会话）**一个都看不到**。
    """
    one = manager.get_engine("one")
    assert one.permissions.allow_tool_for_session("write_file") is True
    assert one.permissions.session_allow_tools == {"write_file"}
    # 状态挂在**这台引擎的 permissions 对象**上（不是模块级、不是项目级）。
    assert one.permissions is manager.get_engine("one").permissions  # 同一会话=同一台引擎

    two = manager.get_engine("two")  # 新会话（换了会话 id）
    assert two is not one
    assert two.permissions is not one.permissions
    assert two.permissions.session_allow_tools == set(), "新会话不许继承上一次的 always"
    assert two.permissions.session_allow_commands == set()


# ── (ii) 负向 A：换会话／换项目 ⇒ 同类敏感动作回到逐条问 ───────────────────────────


def test_negative_always_tool_does_not_survive_a_new_session(manager, tmp_path):
    """**核心负向（顾问逐字要的那条）**：先 always 批准 `write_file` ⇒ **换会话**后，
    同类写动作**必须回到逐条问**（`needs_user=True`），**不许**被上一次的 always 放行。"""
    one = manager.get_engine("one")
    assert one.permissions.allow_tool_for_session("write_file") is True
    tool, args, meta = _write_call(tmp_path)

    # 会话 one：这条 always 生效（对照组——证明记录真的起作用了，不是"整格关掉"）。
    d_same = one.permissions.evaluate(tool, args, meta)
    assert d_same.allowed and not d_same.needs_user, d_same

    # 换一个会话（＝新会话／换项目后新建的会话）：同一条调用**回到逐条问**。
    other = manager.get_engine("the-other-session")
    d_other = other.permissions.evaluate(tool, args, meta)
    assert not d_other.allowed and d_other.needs_user, "新会话必须回到逐条问"
    assert "write_file" not in other.permissions.session_allow_tools


def test_negative_always_tool_does_not_survive_a_different_project(manager, tmp_path):
    """**换项目**那一半：会话记录里的 `grants` 是**按会话 id** 存的；另一个项目（另一个会话）
    读不到它 ⇒ 同类敏感动作照样逐条问。用 `_grants_of` 直接看两边的账。"""
    from coworker.server.manager import _grants_of

    proj_a = manager.get_engine("project-a")
    proj_a.permissions.allow_tool_for_session("write_file")
    proj_a.permissions.allow_tool_for_session("replace_in_file")
    manager.save("project-a", proj_a)

    proj_b = manager.get_engine("project-b")  # 另一个项目里的新会话
    # 空账 `_grants_of` 返回 `{}`（没有 grants 就不建那两格）⇒ "另一个项目读不到 grants"。
    assert _grants_of(proj_b) == {}, "另一个项目不许继承 grants"
    tool, args, meta = _write_call(tmp_path)
    d = proj_b.permissions.evaluate(tool, args, meta)
    assert not d.allowed and d.needs_user
    # 对照组：项目 A 自己那份账还在（不是把记录能力关了）。
    assert _grants_of(proj_a)["tools"] == ["replace_in_file", "write_file"]


# ── (iii) 负向 B：外发类在任何情况下都不被 always 覆盖 ─────────────────────────────


def test_negative_egress_is_never_recorded_by_always(tmp_path):
    """记录这道门（就地复核 W28 红线①）：`allow_tool_for_session` 对外发**拒记**并返回 False。"""
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE)
    assert eng.allow_tool_for_session("web_fetch") is False, "外发不许被 always 记住"
    assert "web_fetch" not in eng.session_allow_tools
    assert eng.allow_tool_for_session("send_money", _Meta(requires_approval=True)) is False
    assert "send_money" not in eng.session_allow_tools
    assert "never covered by a standing approval" in OUTBOUND_NO_STANDING_REASON
    # 对照组：本地写仍可被 always 记住（这条规则不是把"始终允许"整格关掉）。
    assert eng.allow_tool_for_session("write_file") is True


def test_negative_egress_not_covered_even_if_already_sitting_in_the_grant(tmp_path):
    """判定这道门：就算外发**已经被塞进** `session_allow_tools`，`evaluate()` **仍然问人**。"""
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE)
    eng.session_allow_tools.add("web_fetch")  # 绕过记录门，直接注入
    d = eng.evaluate("web_fetch", {"url": "https://example.com/"}, _Meta(requires_approval=True))
    assert not d.allowed and d.needs_user, "外发即使被注入也照旧逐条问"


# ── (iv) 判定顺序：红线＞项目＞（用户/员工档）＞一次授权 ⇒ 一次授权盖不住上面几格 ─────


def test_order_hard_floor_red_line_beats_a_session_command_grant(tmp_path):
    """**红线 ＞ 一次授权（命令白名单那一格）**：把 `rm -rf /` 记进 `session_allow_commands`
    ⇒ `_decide` 会因会话白名单放行，但 **`evaluate` 在它之前先过硬底线** ⇒ 终局拒绝、**不问人**。"""
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE)
    assert eng.allow_command_for_session("rm -rf /") is True  # 记录门不拦这条（它不是外发）
    d = eng.evaluate("run_shell", {"command": "rm -rf /"}, _Meta())
    assert not d.allowed and not d.needs_user, "硬底线是终局拒绝，不是一次能覆盖的问人"
    assert d.hard_floor == "recursive_delete_protected_root"


def test_order_project_scope_beats_a_session_tool_grant(tmp_path):
    """**项目 ＞ 一次授权**：项目具名工具（`delegate_project_task`）**永远要一次项目级决定**——
    把它塞进 `session_allow_tools` 也没用（那一格在漏斗里**更早** return）。"""
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE)
    eng.session_allow_tools.add("delegate_project_task")
    d = eng.evaluate("delegate_project_task", {"goal": "x"}, _Meta())
    assert not d.allowed and d.needs_user
    assert "project scope" in d.reason


def test_order_egress_red_line_beats_a_session_tool_grant(tmp_path):
    """**红线（外发）＞ 一次授权**：外发那一格在漏斗里**比会话白名单更早** ⇒ 注入也不放行。"""
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE)
    eng.session_allow_tools.add("send_money")
    d = eng.evaluate("send_money", {"target": "acct-1"}, _Meta(requires_approval=True))
    assert not d.allowed and d.needs_user
