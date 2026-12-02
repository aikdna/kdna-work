"""**W33 · 工具结果外溢**（第 94 回合，2026-09-28）——落盘＋定位符＋取回指引。

**依据**（本件"先量"读数，`bench/harness-parity/tool_output_census.py`）：**一次 `read_file` 就能把
166,685 字符（≈42,466 token）原样塞进上下文**；`run_shell`（`cat`）也有 20,564 字符（≈5,150 token）。

**硬验收**（派单 §①）：(i) 同一长输入进模型的 token 下降；(ii) 按指引取回**逐字一致**；
**(iii) 负向 A：落盘失败 ⇒ 退回现路径且内容不丢**；**(iv) 负向 B：错定位符 ⇒ 必须显式报错，不许静默返回空**。
**默认关**：没开这一档 ⇒ 工具结果**逐字**照今天进上下文，池仍是 94 件。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from coworker.providers import ToolCall
from coworker.server.manager import SessionManager
from coworker.tools.spill import (
    TOOL_OUTPUT_MAX_CHARS,
    locator_for,
    maybe_spill,
    read_spilled,
    resolve_locator,
    spill_root_for,
)

LONG = "L" * (TOOL_OUTPUT_MAX_CHARS * 3)   # 远超阈值
SHORT = "s" * 100                          # 远低于阈值


def _engine(tmp_path: Path, *, spill: bool = False, truncate: bool = False, session: str = "s-w94"):
    ws = tmp_path / "ws"
    (ws / ".coworker").mkdir(parents=True, exist_ok=True)
    # **走真配置路**：`<workspace>/.coworker/config.toml` 的 `tool_output_spill`（W33 的开关）。
    # **两臂都显式写**：第 110 件起默认值是 True ⇒ "关"那一臂必须**显式关**才测得到老行为。
    # **第 159 件追加**：`read_tool_output` 那一件的注册条件是 **"外溢 **或** 截断层"任一开**
    # （`agent.py:262`）⇒ 要让"老行为那一臂"真的回到 **94**，**两层都得显式关**，
    # 所以这里把 `truncate_layer` 也显式写出来（默认参数＝关，即"老行为"臂）。
    (ws / ".coworker" / "config.toml").write_text(
        f"tool_output_spill = {'true' if spill else 'false'}\n"
        f"truncate_layer = {'true' if truncate else 'false'}\n",
        encoding="utf-8")
    manager = SessionManager(workspace=ws, data_dir=tmp_path / ".coworker")
    return manager, manager.get_engine(session, agent="cowork", workspace=str(ws))


def _msg(engine, content: str, name: str = "read_file"):
    return engine._tool_result_message(ToolCall(id="c1", name=name, arguments={}), {"content": content})


# ── 默认关：逐字不变 ─────────────────────────────────────────────────────────────


def test_explicit_off_on_both_layers_is_byte_identical_and_pool_stays_94(tmp_path):
    """**同批迁移（第 159 件，改名改测意）**：
    原来叫 `test_default_off_is_byte_identical_and_pool_stays_94`（靠"默认关"跑）；
    第 110 件把 W33 翻成默认开之后它已经改成"显式关"那一臂；**第 159 件又把截断层翻成默认开**，
    而 `read_tool_output` 的注册条件是**"外溢或截断层任一开"** ⇒ **老行为那一臂要两层都显式关**（池才回到 94）。
    **断言一个字没动**（逐字不变 ＋ 池 94 ＋ 不落盘）——这正是"显式关掉＝回到今天之前"那条读数。
    """

    _manager, engine = _engine(tmp_path, spill=False)
    assert engine.tool_spill_root is None
    # **同批迁移（第 209 件）**：池由 95 → 96（＋ `find_symbol`）⇒ 两层都显式关时回到 **95**
    # （老行为那一臂 = 今天基线 − `read_tool_output`）。**只改数字，不放宽任何断言**。
    assert len(engine.registry.schemas()) == 96
    assert engine.registry.get("read_tool_output") is None

    message = _msg(engine, LONG)
    # `_tool_result_message` 对 dict 结果走 json.dumps ⇒ 逐字与今天同一条式子。
    assert message["content"] == json.dumps({"content": LONG}, default=str)
    assert "spill" not in (message.get("_spill") or {})


def test_the_new_default_is_on_and_pool_is_95(tmp_path):
    """**第 110 件的"默认值已改"**：`tool_output_spill` 默认 **True** ⇒ 池 **95**（94 原生 ＋ 取回那件）。"""

    ws = tmp_path / "ws-default"
    (ws / ".coworker").mkdir(parents=True)
    manager = SessionManager(workspace=ws, data_dir=tmp_path / ".coworker-default")
    engine = manager.get_engine("s-w110", agent="cowork", workspace=str(ws))

    assert engine.tool_spill_root is not None                 # **默认开**
    assert len(engine.registry.schemas()) == 97               # 94 ＋ read_tool_output ＋ find_symbol ＋ office_document


def test_switch_is_wired_through_config(tmp_path):
    _manager, engine = _engine(tmp_path, spill=True)
    assert engine.tool_spill_root is not None
    assert engine.registry.get("read_tool_output") is not None      # 开了才注册这一件
    assert len(engine.registry.schemas()) == 97                     # 94 ＋ 取回那一件 ＋ find_symbol ＋ office_document


# ── 机制：超阈值 ⇒ 定位符＋取回指引（**不带正文**）／没超 ⇒ 原样 ─────────────────


def test_long_result_is_replaced_by_locator_and_note(tmp_path):
    _manager, engine = _engine(tmp_path, spill=True)
    message = _msg(engine, LONG)
    content = str(message["content"])

    assert "spilled to disk" in content
    assert "read_tool_output(locator=" in content        # **取回指引**
    assert LONG not in content                            # **一个字节的正文都不带**
    assert len(content) < 1_000                           # 进上下文的那份**很小**
    meta = message.get("_spill") or {}
    assert meta.get("spilled") is True
    assert meta.get("total_chars") == len(json.dumps({"content": LONG}, default=str))
    # 定位符是**按落盘的那份内容**定的（`json` 包了一层）⇒ 拿记账里的那个来核对。
    assert meta.get("locator") in content


def test_short_result_is_untouched(tmp_path):
    _manager, engine = _engine(tmp_path, spill=True)
    message = _msg(engine, SHORT)
    assert SHORT in str(message["content"])
    assert "spill" not in (message.get("_spill") or {})


# ── (ii) 取回：**逐字一致**（含分页首尾相接）────────────────────────────────────────


def test_retrieval_is_byte_identical(tmp_path):
    _manager, engine = _engine(tmp_path, spill=True)
    message = _msg(engine, LONG)
    locator = (message["_spill"])["locator"]
    on_disk = Path(message["_spill"]["path"]).read_text(encoding="utf-8")

    back = engine.registry.execute("read_tool_output", {"locator": locator})

    assert "error" not in back
    assert back["text"] == on_disk                        # **逐字一致**（与盘上那份）
    assert LONG in on_disk                                # 原文在里面（json 包了一层，用包含判）


def test_paging_slices_concatenate_to_the_original(tmp_path):
    root = tmp_path / "spillroot"
    text = "".join(f"row {i:05d}\n" for i in range(2_000))
    _inline, meta = maybe_spill(text, root=root)
    assert meta is not None

    pieces, cursor = [], 0
    for _ in range(200):                                  # 有界循环：不靠"应该能读完"
        page = read_spilled(meta["locator"], root=root, start=cursor, max_chars=1_000)
        assert "error" not in page
        pieces.append(page["text"])
        if not page["has_more"]:
            break
        cursor = page["next_start"]
    assert "".join(pieces) == text                        # **首尾相接＝原文**


# ── (iii) 负向 A：**落盘失败 ⇒ 退回现路径，内容不丢** ────────────────────────────


def test_negative_a_write_failure_falls_back_to_the_original(tmp_path):
    blocker = tmp_path / "a_plain_file"
    blocker.write_text("not a directory", encoding="utf-8")
    broken_root = blocker / "spill"                        # mkdir 会炸（NotADirectoryError）

    inline, meta = maybe_spill(LONG, root=broken_root)

    assert meta is None                                    # **没落盘**
    assert inline == LONG                                  # **原文照走，一个字没丢**


def test_negative_a_engine_path_falls_back_too(tmp_path):
    _manager, engine = _engine(tmp_path, spill=True)
    blocker = tmp_path / "a_plain_file"
    blocker.write_text("not a directory", encoding="utf-8")
    engine.tool_spill_root = blocker / "spill"

    message = _msg(engine, LONG)

    assert LONG in str(message["content"])                 # **内容在**（退回现路径）
    assert "spill" not in (message.get("_spill") or {})


# ── (iv) 负向 B：错定位符／文件不在 ⇒ **显式报错**，绝不静默返回空 ──────────────────


@pytest.mark.parametrize(
    "locator",
    ["", "spill:", "spill:zzzzzzzzzzzzzzzz", "spill:0123456789abcdef", "../../etc/passwd",
     "not-a-locator", "spill:0123456789ABCDEF"],
)
def test_negative_b_bad_locator_errors_loudly(tmp_path, locator):
    root = tmp_path / "spillroot"
    root.mkdir()
    out = read_spilled(locator, root=root)
    assert "error" in out                                  # **报错**（**不是** `{"content": ""}`）
    assert out.get("content") != ""                        # 空内容也不算"成功取回"


def test_negative_b_deleted_file_errors_loudly(tmp_path):
    root = tmp_path / "spillroot"
    text = "x" * 5_000
    _inline, meta = maybe_spill(text, root=root)
    Path(meta["path"]).unlink()                            # 盘上那份被删了

    out = read_spilled(meta["locator"], root=root)

    assert out["error"] == "no such spilled tool result"


def test_locator_shape_is_the_only_accepted_one(tmp_path):
    root = tmp_path / "spillroot"
    root.mkdir()
    good = locator_for("hello")
    assert resolve_locator(good, root=root) is not None
    for bad in ("spill:../x", "spill:0123456789abcde", "spill:0123456789abcdef0", "spill:.././x"):
        assert resolve_locator(bad, root=root) is None


def test_per_session_roots_do_not_mix(tmp_path):
    a = spill_root_for(tmp_path, "session one")
    b = spill_root_for(tmp_path, "session two")
    assert a != b
    assert " " not in a.name                                # 会话名被规整成安全目录名
