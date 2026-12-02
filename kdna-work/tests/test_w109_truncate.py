"""**W33 补半件 · 截断层（行／字节）**（第 109 回合，2026-09-28）。

对面两层：**① 截断层**（`2000 行 / 50KB` ⇒ 落盘、**保留 7 天**）＋ **② prune 层**（常数已登记、**默认仍关**）。
我们原来只有 W33 那层"单条 2,000 字符"；本件补①：**撞到就留头 `KEEP_LINES` 行 ＋ 全文落盘**。
"""

from __future__ import annotations

import os
import json
import time
from pathlib import Path

import pytest

from coworker.providers import ToolCall
from coworker.server.manager import SessionManager
from coworker.tools.truncate import (KEEP_LINES, RETENTION_DAYS, TRUNCATE_MAX_BYTES,
                                     TRUNCATE_MAX_LINES, exceeds, purge_expired,
                                     spill_if_too_big)

BIG = "".join(f"line {i:06d} " + "x" * 40 + "\n" for i in range(TRUNCATE_MAX_LINES + 500))
SMALL = "just a short result\n"


def _engine(tmp_path: Path, name: str, **cfg):
    ws = tmp_path / name / "ws"
    (ws / ".coworker").mkdir(parents=True)
    if cfg:
        (ws / ".coworker" / "config.toml").write_text(
            "\n".join(f"{k} = {v}" for k, v in cfg.items()) + "\n", encoding="utf-8")
    manager = SessionManager(workspace=ws, data_dir=tmp_path / name / "state")
    return manager.get_engine(name, agent="cowork", workspace=str(ws))


# ── 阈值 ────────────────────────────────────────────────────────────────────


def test_thresholds_match_the_registered_values():
    assert (TRUNCATE_MAX_LINES, TRUNCATE_MAX_BYTES, RETENTION_DAYS) == (2_000, 50_000, 7)
    over, stats = exceeds(BIG)
    assert over is True and "lines" in stats["why"] or "bytes" in stats["why"]
    assert exceeds(SMALL)[0] is False                      # **短的绝不动**
    assert exceeds("\n" * 2_001)[1]["why"].startswith("lines 2001 > 2000")   # **行数**那一条
    assert exceeds("x" * 50_001)[1]["why"].startswith("bytes 50001 > 50000")  # **字节**那一条


# ── (i)(ii) 截断发生 ＋ 落盘 ＋ 取回逐字一致 ───────────────────────────────


def test_truncation_keeps_the_head_and_spills_the_whole_thing(tmp_path):
    root = tmp_path / "spill"

    inline, meta = spill_if_too_big(BIG, root=root)

    assert meta is not None and meta["truncated"] is True
    assert meta["lines"] == TRUNCATE_MAX_LINES + 500 and meta["bytes"] > TRUNCATE_MAX_BYTES
    assert len(inline) < len(BIG)                          # **真的截了**
    assert inline.startswith("\n".join(BIG.splitlines()[:KEEP_LINES]))   # **开头在**
    assert "locator: " in inline and "read_tool_output" in inline        # **取回指引在**
    assert "kept for 7 days" in inline                                   # **保留期写在指引里**
    assert Path(meta["path"]).read_text(encoding="utf-8") == BIG         # **取回＝原文（逐字）**


def test_small_results_are_untouched(tmp_path):
    inline, meta = spill_if_too_big(SMALL, root=tmp_path / "spill")
    assert inline == SMALL and meta is None


@pytest.mark.parametrize('filler', ['x', '中文材料'])
def test_single_line_json_has_a_utf8_bounded_head_and_lossless_readback(tmp_path, filler):
    from coworker.tools.spill import read_spilled

    body = json.dumps({'content': 'HEAD-头部事实' + filler * 60_000 + 'TAIL-尾部事实'},
                      ensure_ascii=False)
    assert '\n' not in body and len(body.encode('utf-8')) > TRUNCATE_MAX_BYTES
    root = tmp_path / 'single-line'
    inline, meta = spill_if_too_big(body, root=root)
    assert meta is not None
    head = inline.split('\n… [truncated:', 1)[0]
    # Literal contract bounds keep this a meaningful size failure on the old producer.
    assert 0 < len(head.encode('utf-8')) <= 12_000
    assert len(inline.encode('utf-8')) <= 13_000
    assert body.startswith(head) and 'HEAD-头部事实' in head
    assert 'TAIL-尾部事实' not in head
    assert meta['locator'] in inline and 'read_tool_output' in inline
    assert Path(meta['path']).read_bytes() == body.encode('utf-8')
    pages, start = [], 0
    while True:
        page = read_spilled(meta['locator'], root=root, start=start)
        assert 'error' not in page and page['start'] == start
        assert len(page['text']) <= 20_000
        pages.append(page['text'])
        if not page['has_more']:
            assert page['next_start'] is None
            break
        assert page['next_start'] > start
        start = page['next_start']
    assert ''.join(pages) == body


# ── (v) fail-safe：落盘失败 ⇒ 退回现路径、不丢内容 ─────────────────────────


def test_negative_fail_safe_returns_the_original_when_the_spill_fails(tmp_path):
    blocker = tmp_path / "a_plain_file"
    blocker.write_text("not a directory", encoding="utf-8")

    inline, meta = spill_if_too_big(BIG, root=blocker / "spill")

    assert meta is None and inline == BIG                  # **一个字都没丢**


# ── (iii) 清理：过期文件被清 ───────────────────────────────────────────────


def test_purge_removes_expired_and_keeps_fresh(tmp_path):
    """**同批迁移（第 160 件，改名改测意）**：本用例原来用 `fresh.txt`／`stale.txt` 这种**随手起的名字**；
    第 160 件给清理加了**白名单**（只删**我们落盘的那种名字** `^[0-9a-f]{16}\\.txt$`）⇒
    这里改成**我们真实的命名形状**，否则它测的就不是"我们的清理"而是"别人的清理"了。**断言口径没变**。
    """
    root = tmp_path / "spill"
    root.mkdir()
    fresh = root / "0123456789abcdef.txt"     # 我们的命名形状（16 位十六进制）
    stale = root / "fedcba9876543210.txt"
    fresh.write_text("new\n", encoding="utf-8")
    stale.write_text("old\n", encoding="utf-8")
    aged = time.time() - (RETENTION_DAYS + 1) * 86_400
    os.utime(stale, (aged, aged))

    report = purge_expired(root, days=RETENTION_DAYS)

    assert report["removed"] == 1 and report["kept"] == 1
    assert fresh.is_file() and not stale.exists()


def test_purge_only_touches_files_with_our_naming_shape(tmp_path):
    """**第 160 件 · 白名单**：名字不是我们那种形状的 `.txt` ⇒ **跳过、绝不删**（`skipped` 计数）。"""
    root = tmp_path / "spill-whitelist"
    root.mkdir()
    ours = root / "0011223344556677.txt"
    other = root / "somebody-elses-notes.txt"
    ours.write_text("ours\n", encoding="utf-8")
    other.write_text("not ours\n", encoding="utf-8")
    aged = time.time() - 400 * 86_400          # **两份都很旧**
    os.utime(ours, (aged, aged))
    os.utime(other, (aged, aged))

    report = purge_expired(root, days=RETENTION_DAYS)

    assert report["removed"] == 1 and report["skipped"] == 1
    assert not ours.exists() and other.is_file()


def test_purge_never_deletes_user_artifacts(tmp_path):
    """**第 160 件 · 负向（真跑）**：把一份**用户产物**放进同一个目录（而且比保留期**老得多**）⇒
    **清理之后它必须逐字还在**（前后 sha256 相同）。"""
    import hashlib

    root = tmp_path / "spill-user"
    root.mkdir()
    ours = root / "89abcdef01234567.txt"
    ours.write_text("our spilled output\n", encoding="utf-8")
    user = root / "USER-ARTIFACT.txt"
    user.write_text("the user's own artifact\n", encoding="utf-8")
    user_md = root / "report.md"
    user_md.write_text("the user's report\n", encoding="utf-8")
    aged = time.time() - 400 * 86_400
    for path in (ours, user, user_md):
        os.utime(path, (aged, aged))
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (user, user_md)}

    report = purge_expired(root, days=RETENTION_DAYS)

    assert report["removed"] == 1 and report["skipped"] == 1
    assert not ours.exists()
    for path in (user, user_md):
        assert path.is_file(), f"{path.name} 被误删了"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before[path.name]


def test_purge_is_a_noop_without_a_root(tmp_path):
    assert purge_expired(None)["removed"] == 0
    assert purge_expired(tmp_path / "nope")["removed"] == 0
    assert purge_expired(None)["skipped"] == 0        # 第 160 件：没有 root 时三态都是 0


# ── 引擎接线：**默认已翻成"开"**（第 159 件）；**显式关掉＝逐字回到今天之前** ──────


def test_engine_explicit_off_is_byte_identical(tmp_path):
    """**同批迁移（第 159 件）**：原来这条叫 `test_engine_default_off_is_byte_identical`、
    靠"默认关"来跑；**默认翻成"开"之后，它改成显式 `truncate_layer = false`** ——
    **断言一个字没动**（这正是"显式关掉＝逐字回到今天行为"那条读数）。
    """
    engine = _engine(tmp_path, "explicit-off", truncate_layer="false")
    engine.tool_spill_root = tmp_path / "spill"

    message = engine._tool_result_message(ToolCall(id="c1", name="read_file",
                                                   arguments={"path": "x"}), BIG)

    # **显式关 ⇒ 截断层不插手**；长的东西照旧走 **W33 那层**（整条换 locator）——这就是今天之前的行为。
    assert "_truncated" not in message
    assert "_spill" in message and "locator:" in str(message["content"])
    assert str(message["content"]).startswith("[tool result spilled to disk")


def test_engine_truncates_when_enabled_and_keeps_the_trace_out_of_the_feed(tmp_path):
    engine = _engine(tmp_path, "on", truncate_layer="true")
    engine.tool_spill_root = tmp_path / "spill"

    message = engine._tool_result_message(ToolCall(id="c1", name="read_file",
                                                   arguments={"path": "x"}), BIG)

    assert message["_truncated"]["truncated"] is True
    assert len(str(message["content"])) < len(BIG)
    assert Path(message["_truncated"]["path"]).read_text(encoding="utf-8") == BIG
    feed = engine._outbound_messages()
    assert not any("_truncated" in m for m in feed)        # **留痕只在本会话记录里**


def test_engine_default_is_now_on(tmp_path):
    """**第 159 件的新默认**：不写 `truncate_layer` ⇒ **截断层参与**（撞到就留头 ＋ 落盘）。"""
    engine = _engine(tmp_path, "default-on")
    engine.tool_spill_root = tmp_path / "spill"

    message = engine._tool_result_message(ToolCall(id="c1", name="read_file",
                                                   arguments={"path": "x"}), BIG)

    assert message["_truncated"]["truncated"] is True
    assert len(str(message["content"])) < len(BIG)
    assert Path(message["_truncated"]["path"]).read_text(encoding="utf-8") == BIG

    # **短的不动**（纯省是"撞到才截"，不是"见谁都截"）
    short = engine._tool_result_message(ToolCall(id="c2", name="read_file",
                                                arguments={"path": "y"}), SMALL)
    assert "_truncated" not in short


def test_tool_pool_and_prune_constants_are_untouched(tmp_path):
    """**默认仍 94（一件不缩）**；**开了截断层才多 `read_tool_output` 那一件**——因为截断提示里点名了它
    （**承诺必须为真**，与第 106 件 R4 同一条纪律）；prune 层**只登记常数、默认仍关**。"""

    from coworker.tools.spill import (PRUNE_MINIMUM, PRUNE_PROTECT, PRUNE_PROTECTED_TOOLS,
                                      TOOL_OUTPUT_MAX_CHARS)

    default = _engine(tmp_path, "pool-default")
    # **第 110 件起 W33 默认开** ⇒ 默认池 95（94 原生 ＋ 取回那件）；**一件都没被删**。
    assert len(default.registry.schemas()) == 97         # 94 原生 ＋ 取回那件 ＋ find_symbol ＋ office_document
    assert default.registry.get("read_tool_output") is not None

    on = _engine(tmp_path, "pool-on", truncate_layer="true")
    assert len(on.registry.schemas()) == 97               # 94 ＋ 取回那件 ＋ find_symbol ＋ office_document
    assert on.registry.get("read_tool_output") is not None
    assert (PRUNE_MINIMUM, PRUNE_PROTECT, PRUNE_PROTECTED_TOOLS) == (20_000, 40_000, ("skill",))
    assert TOOL_OUTPUT_MAX_CHARS == 2_000                  # **W33 那层一个字没改**


# ── 第 161 件 · 影子路径负向：清理的**真触发点**在能力件正文之外（建会话时）──────────────


def test_engine_build_purge_never_deletes_user_artifacts(tmp_path):
    """**第 161 件（普查补的负向 · 真跑）**：`purge_expired` 的**真触发点不在能力件正文里**——
    它是**建会话时**被调的（`coworker/agent.py:503-508`：`spill_root is not None and truncate_layer`
    ⇒ `purge_expired(spill_root)`）。第 160 件那条负向是**直接调 `purge_expired`**；这一条走**真建会话路径**：
    在会话自己的 spill 目录里放"我们落盘的一份（够旧）＋用户的一份 `.txt`（同样够旧）"，
    **再建一次同一会话（新 manager）⇒ 建会话时那次清理必须：删我们的、逐字留下用户的**。
    """
    import hashlib
    import os
    import time

    first = _engine(tmp_path, "sess-purge")
    root = first.tool_spill_root
    assert root is not None                                # 默认（截断层开）就有落盘根
    root.mkdir(parents=True, exist_ok=True)
    ours = root / "89abcdef01234567.txt"                   # 我们的落盘命名形状（16 位十六进制）
    user_txt = root / "USER-ARTIFACT.txt"                  # 用户的产物：形状不对 ⇒ 必须不动
    user_md = root / "report.md"
    for path in (ours, user_txt, user_md):
        path.write_text(f"{path.name} body\n", encoding="utf-8")
    aged = time.time() - 400 * 86_400                      # 比 RETENTION_DAYS 老得多
    for path in (ours, user_txt, user_md):
        os.utime(path, (aged, aged))
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (user_txt, user_md)}

    # **同会话再建一次（新 manager）** ⇒ 建会话路径上的那次清理真跑。
    ws = tmp_path / "sess-purge" / "ws"
    (ws / ".coworker").mkdir(parents=True, exist_ok=True)
    second = SessionManager(workspace=ws, data_dir=tmp_path / "sess-purge" / "state").get_engine(
        "sess-purge", agent="cowork", workspace=str(ws))
    assert second.tool_spill_root == root                  # 同一会话 ⇒ 同一落盘根

    assert not ours.exists()                               # 我们的过期落盘 ⇒ 被清
    for path in (user_txt, user_md):
        assert path.is_file(), f"{path.name} 被建会话时的清理误删了"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before[path.name]


def test_truncate_alone_keeps_every_baseline_tool_and_adds_only_the_retriever(tmp_path):
    """**第 161 件 · 改池负向**：`read_tool_output` 的注册条件是**"外溢 或 截断层任一开"**
    （`coworker/agent.py:261-262`）——**隐藏点**：只翻截断层（`tool_output_spill=false`）也会**改池**。
    本件把这条"或"钉住：**基线 94 件一件不许被挤掉**，**且只多取回那一件**（多一件或漏一件都必红）。
    """
    both_off = _engine(tmp_path, "pool-base", tool_output_spill="false",
                       truncate_layer="false")
    base_schemas = both_off.registry.schemas()
    baseline = {s.get("function", {}).get("name") for s in base_schemas}
    # **同批迁移（第 209 件）**：基线由 95 → 96（＋ `find_symbol`）⇒ 截断层显式关时是 **95**。
    assert len(base_schemas) == 96 and "read_tool_output" not in baseline

    trunc_only = _engine(tmp_path, "pool-trunc", tool_output_spill="false",
                         truncate_layer="true")
    names = {s.get("function", {}).get("name") for s in trunc_only.registry.schemas()}

    assert baseline - names == set()                       # 95 件一件没被挤掉（＋ find_symbol／第 209 件）
    assert names - baseline == {"read_tool_output"}        # 只多这一件（"或"条件生效）
