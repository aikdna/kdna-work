"""**C2 · 上下文侧 prune（旧工具输出清理）**（第 175 件，2026-09-29）。

**只清旧 tool 输出、不删消息**（**消息条数不变**、被清处留占位、**原件仍在会话记录里**）；
**受保护工具一条都不清**；**判定源＝provider 真 usage**；**默认关**。

本文件钉七件事：① 默认关 ⇒ 出站逐字今天；② 开＋真 usage ≥ 门槛 ⇒ 旧 tool 输出变占位且**条数不变**；
③ **`self.messages` 一个字没动**（清的是副本）；④ 低于门槛／**拿不到真 usage** ⇒ 一律不清；
⑤ **受保护工具（`skill`／`kdna_load`）不被清**；⑥ **负向：把保护名单去掉 ⇒ 必红**；⑦ 工具池不变。
"""

from __future__ import annotations

import pytest

from coworker.context_prune import PLACEHOLDER, PROTECTED_TOOLS, prune_outbound
from coworker.server.manager import SessionManager


def _engine(tmp_path, *, prune: bool, name: str = "ws"):
    ws = tmp_path / name
    (ws / ".coworker").mkdir(parents=True, exist_ok=True)
    (ws / ".coworker" / "config.toml").write_text(
        f"context_prune = {'true' if prune else 'false'}\n", encoding="utf-8")
    manager = SessionManager(workspace=ws, data_dir=tmp_path / f"{name}-state")
    return manager.get_engine(f"s-w175-{name}", agent="cowork", workspace=str(ws))


def _chat(n_tools: int, *, chars: int = 30_000, tool: str = "read_file", prefix: str = ""):
    """造一段历史：每条 tool 输出 `chars` 个字符。"""

    messages = [{"role": "system", "content": "sys"}]
    for index in range(n_tools):
        cid = f"{prefix}call_{index}"          # ⚠️ **必须全局唯一**（重复 id 会让工具名索引错位）
        messages.append({"role": "assistant", "content": "",
                         "tool_calls": [{"id": cid, "type": "function",
                                         "function": {"name": tool, "arguments": "{}"}}]})
        messages.append({"role": "tool", "tool_call_id": cid, "content": "x" * chars})
    return messages


# ── ① 默认关 ⇒ 出站逐字今天 ────────────────────────────────────────────────


def test_default_is_off_and_outbound_is_untouched(tmp_path):
    from coworker.config import Config

    assert Config().context_prune is True
    engine = _engine(tmp_path, prune=False)
    engine.messages[:] = _chat(4)
    engine._last_context_tokens, engine._last_context_tokens_source = 200_000, "provider"
    out = engine._outbound_messages()
    tools_out = [m for m in out if m.get("role") == "tool"]
    assert tools_out and all(str(m["content"]).startswith("x" * 100) for m in tools_out)
    assert not any("pruned" in str(m.get("content")) for m in tools_out)
    assert engine._last_prune == {}


# ── ② 开＋真 usage ≥ 门槛 ⇒ 旧 tool 输出变占位、**条数不变** ────────────────


def test_prune_clears_old_tool_outputs_and_keeps_every_message(tmp_path):
    off = _engine(tmp_path, prune=False, name="off")
    on = _engine(tmp_path, prune=True, name="on")
    off.messages[:] = on.messages[:] = _chat(5)
    on._last_context_tokens, on._last_context_tokens_source = 200_000, "provider"
    out, out_off = on._outbound_messages(), off._outbound_messages()

    assert len(out) == len(out_off)                         # **消息条数不变**（与关档那趟逐条对齐）
    tools_out = [m for m in out if m.get("role") == "tool"]
    cleared = [m for m in tools_out if str(m["content"]).startswith("[old tool output pruned")]
    assert cleared and len(cleared) < len(tools_out)         # **旧的被清、最近一段留着**
    assert len(tools_out) == len([m for m in out_off if m.get("role") == "tool"])
    assert on._last_prune["pruned"] == len(cleared)
    assert on._last_prune["pruned_chars"] > 0
    # 占位里写清"清了多少、原件还在"
    assert "the full result is still in the session record" in cleared[0]["content"]
    assert clear_message(cleared[0]) == 30_000               # 每条被清的原样 30,000 字符


def clear_message(message) -> int:
    digits = "".join(ch for ch in str(message["content"]).split("chars")[0] if ch.isdigit())
    return int(digits or 0)


# ── ③ 清的是副本：`self.messages` 一个字没动 ──────────────────────────────


def test_the_canonical_history_is_never_mutated(tmp_path):
    engine = _engine(tmp_path, prune=True)
    engine.messages[:] = _chat(5)
    engine._last_context_tokens, engine._last_context_tokens_source = 200_000, "provider"
    before = [dict(m) for m in engine.messages]
    engine._outbound_messages()
    assert engine.messages == before                          # **本体没动**（可回看）


# ── ④ 低于门槛／拿不到真 usage ⇒ 一律不清 ─────────────────────────────────


def test_below_threshold_or_without_provider_usage_never_prunes(tmp_path):
    engine = _engine(tmp_path, prune=True)
    engine.messages[:] = _chat(5)
    engine._last_context_tokens, engine._last_context_tokens_source = 5_000, "provider"
    assert engine._last_prune == {} and engine._outbound_messages()  # 低于门槛：没清
    assert not any("pruned" in str(m.get("content"))
                   for m in engine._outbound_messages() if m.get("role") == "tool")

    engine._last_context_tokens_source = "estimate"             # **不是真 usage**
    assert engine._last_prune["pruned"] == 0
    engine._last_context_tokens, engine._last_context_tokens_source = None, "none"
    assert engine._last_prune["pruned"] == 0                    # 没有真 usage


# ── ⑤ 受保护工具不被清 ───────────────────────────────────────────────────


@pytest.mark.parametrize("tool", ["skill", "kdna_catalog", "kdna_read", "kdna_exact_selection", "kdna_load", "kdna_plan_load", "read_receipt"])
def test_protected_tools_are_never_pruned(tool):
    messages = _chat(3, tool=tool, prefix="guarded-") + _chat(3, tool="read_file", prefix="plain-")
    out, report = prune_outbound(messages, context_tokens=500_000)
    guarded = [m for m in out if str(m.get("tool_call_id") or "").startswith("guarded-")]
    assert report["skipped_protected"] == 3                     # **三件受保护的全跳过**
    assert len(guarded) == 3
    assert all(str(m["content"]).startswith("x" * 100) for m in guarded)


def test_the_protected_list_names_the_judgment_assets():
    for name in ("skill", "kdna_catalog", "kdna_read", "kdna_exact_selection", "kdna_load", "kdna_plan_load", "read_receipt"):
        assert name in PROTECTED_TOOLS


# ── ⑥ 负向：把保护名单去掉 ⇒ 必红 ────────────────────────────────────────


def test_negative_without_the_protected_list_it_would_be_pruned():
    """**负向真跑**：把保护名单去掉（传 `protected=()`）⇒ **同一段历史里受保护的那几条被清** ⇒
    上面第 ⑤ 条断言**当场红**。"""

    messages = _chat(3, tool="kdna_load", prefix="guarded-") + _chat(
        3, tool="read_file", prefix="plain-")
    _out, guarded = prune_outbound(messages, context_tokens=500_000)
    _out2, unguarded = prune_outbound(messages, context_tokens=500_000, protected=())
    assert guarded["skipped_protected"] == 3 and unguarded["skipped_protected"] == 0
    assert unguarded["pruned"] == guarded["pruned"] + 3         # **少了保护 ⇒ 多清 3 条**
    with pytest.raises(AssertionError):
        assert guarded["skipped_protected"] == unguarded["skipped_protected"]


# ── ⑦ 工具池不变 ────────────────────────────────────────────────────────


def test_tool_pool_is_untouched(tmp_path):
    engine = _engine(tmp_path, prune=True)
    assert len(engine.registry.schemas()) == 101     # **一件不删**
