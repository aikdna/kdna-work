"""**权限作用域：指挥裁定（第 121-b 件，2026-09-28）**——两档＋红线，只加测试与口径，不改语义。

**裁定（逐字）**：
* **交互 `always`**（用户在界面上显式点的「总是允许」）＝ **本会话 ＋ 本项目的工具级授权**
  （用户显式授予、**可一键撤**、**必须留痕**）；
* **运行／自动化 `always`** ＝ **本任务**（W21 原文照旧）；
* **三类红线在任何档下都不被覆盖**（外发／解密与凭据／致命三件套）。

**"本会话 ⊆ 本项目"是怎么保证的**：**会话的工作区（＝它的项目）开聊之后不移动**——
`server/manager.py::add_root` 里 `has_context = record.message_count > 0` 之后，新加的文件夹
**只作为额外 root**，**"the workspace never moves mid-conversation"**。⇒ **"同一会话内换项目"
不是可达状态**；可达的等价形是"**新项目＝新会话**"。下面第 1／2 条把这两点钉住。

无网络、无模型、无界面。
"""

from __future__ import annotations

import pytest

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


def _write(tmp_path, name="a.txt"):
    return "write_file", {"path": str(tmp_path / name), "content": "x"}, _Meta(category="file")


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    return SessionManager(
        workspace=tmp_path, data_dir=tmp_path / "sessions", provider=OfflineProvider()
    )


# ── (i)(ii) 本会话 ⊆ 本项目：会话的工作区开聊后不移动 ⇒ "同一会话内换项目"不可达 ─────────


def test_read_session_spans_exactly_one_project_workspace_never_moves(manager, tmp_path):
    """**读数**：一个会话只有一个工作区（＝它的项目）；**开聊之后再加文件夹，工作区不移动**
    （另一个文件夹只变成额外 root）⇒ 会话**不会**跨两个项目 ⇒ "本会话 ⊆ 本项目"成立。"""
    proj_a = tmp_path / "proj_a"
    proj_a.mkdir()
    assert manager.add_root("s", str(proj_a), writable=True)["ok"] is True  # 创建期：成为工作区
    eng = manager.get_engine("s")
    eng.messages.append({"role": "user", "content": "hi", "ts": 0.0})  # 开聊（有上下文）
    manager.save("s", eng)
    ws_before = manager.session_store.load("s").workspace
    assert ws_before == str(proj_a.resolve())

    proj_b = tmp_path / "proj_b"
    proj_b.mkdir()
    assert manager.add_root("s", str(proj_b), writable=True)["ok"] is True
    # **工作区不移动**（`add_root` 的逐字承诺）——proj_b 只是额外 root。
    assert manager.session_store.load("s").workspace == ws_before
    root_paths = {p.path for p in eng.roots}
    assert proj_a.resolve() in root_paths and proj_b.resolve() in root_paths
    # 交互 always 挂在这台**会话**引擎上（工具级）。
    assert eng.permissions.allow_tool_for_session("write_file") is True
    assert eng.permissions.session_allow_tools == {"write_file"}


def test_negative_new_project_is_a_new_session_so_the_interactive_grant_does_not_apply(
    manager, tmp_path
):
    """**可达的"换项目"＝新会话 ⇒ 交互 always 不生效**（回到逐条问）。
    "同一会话内换项目"不可达（上一条已证），所以这一格是它**唯一**的可达形。"""
    a = manager.get_engine("project-a")
    a.permissions.allow_tool_for_session("write_file")
    tool, args, meta = _write(tmp_path)
    assert a.permissions.evaluate(tool, args, meta).allowed  # 对照组：本项目会话内生效

    b = manager.get_engine("project-b")  # 换项目 ⇒ 新会话
    d = b.permissions.evaluate(tool, args, meta)
    assert not d.allowed and d.needs_user, "新项目（新会话）必须回到逐条问"


# ── (iii) 留痕（可查）＋ 一键撤 ⇒ 同类动作回到逐条问 ─────────────────────────────


def test_grant_is_auditable_and_revoke_returns_to_the_ask_path(manager, tmp_path):
    """**留痕字段**：`session_grants(sid)` ⇒ `{ok, session_id, mode, running, tools, commands}`
    （谁／哪个会话／哪条工具都在里头；`engine._audit` 那一行另带 `stage="approval_resolved"`、
    `approval="always_tool"`、`tool`、`session_id`）。
    **一键撤**：`revoke_session_grant` 之后，**同类动作回到逐条问**。"""
    eng = manager.get_engine("s")
    assert eng.permissions.allow_tool_for_session("write_file") is True
    manager.save("s", eng)

    snap = manager.session_grants("s")
    assert snap["ok"] is True and snap["session_id"] == "s"
    assert snap["tools"] == ["write_file"] and snap["commands"] == []
    assert snap["running"] is False

    tool, args, meta = _write(tmp_path)
    assert eng.permissions.evaluate(tool, args, meta).allowed  # 撤之前：会话内自动放行

    assert manager.revoke_session_grant("s", {"kind": "tool", "value": "write_file"})["ok"] is True
    assert manager.session_grants("s")["tools"] == []
    d = eng.permissions.evaluate(tool, args, meta)
    assert not d.allowed and d.needs_user, "撤了之后同类动作回到逐条问"


def test_revoke_does_not_touch_mode_or_other_grants(manager):
    """**撤一条不动别的**（不是"重置"）：撤 `write_file` ⇒ `replace_in_file` 那条仍在。"""
    eng = manager.get_engine("s")
    eng.permissions.allow_tool_for_session("write_file")
    eng.permissions.allow_tool_for_session("replace_in_file")
    manager.save("s", eng)
    manager.revoke_session_grant("s", {"kind": "tool", "value": "write_file"})
    assert manager.session_grants("s")["tools"] == ["replace_in_file"]
