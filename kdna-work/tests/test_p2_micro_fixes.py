"""Regression tests for Wave E Pillar E1's 3 P2 micro-fixes:
1. `answer_claims.py`: allow prose editing phrases like `（asset:..., sha256:...）...改写成稿`
   without losing 100% strict interception of real disk-delivery words, bare `成稿` checksum
   claims, fabricated digests, or unchecked local paths.
2. `tools/office_docs.py`: extend `_RATIO_LABEL_RE` with `比例|增幅|跌幅|增速`; resolve sub-table
   row-sliced chart series legends via explicit `header_row` or auto-detected `min_row - 1`
   non-numeric header strings, while keeping `search_tools("office_document") < 1,800 chars`.
3. `provenance.py`: catch `OSError` (`ENAMETOOLONG`) on `target.is_file()` when `run_shell`
   carries long multi-line scripts.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook

from coworker.agents.base import AgentContext
from coworker.answer_claims import annotate_answer, make_answer_auditor
from coworker.catalog import expand
from coworker.provenance import ProvenanceLedger, describe_action
from coworker.server.manager import SessionManager
from coworker.tools import ToolRegistry
from coworker.tools.tool_directory import search_function


def _registry(ws: Path) -> ToolRegistry:
    ctx = AgentContext(workspace=ws)
    reg = ToolRegistry()
    reg.register_all(expand(["files"], ctx))
    return reg


# ── P2-1: answer_claims.py `改写成稿` false-positive fix & strict security ────


def test_answer_claims_allows_editing_prose_after_verified_kdna_source_citation(tmp_path: Path):
    digest = hashlib.sha256(b"human-writing-system-1.0.1").hexdigest()
    attribution = {
        "selection_mode": "selected",
        "asset_id": "asset:human-writing-system",
        "asset_sha256": f"sha256:{digest}",
    }
    auditor = make_answer_auditor([tmp_path], selected_judgment=lambda: attribution)

    legitimate_citations = [
        f"本文严格依据《活人感写作》（asset:human-writing-system，sha256:{digest}）中本轮已加载正文的条目改写成稿。",
        f"以下短讯按照（asset:human-writing-system, sha256:{digest}）润色成稿。",
        f"已参照判断资产（asset:human-writing-system，sha256:{digest}）整理成稿，正文如下。",
        f"判断系统为「活人感写作」1.0.1，原件 SHA-256 {digest}，据此编辑成稿。",
    ]
    for answer in legitimate_citations:
        visible, check = auditor(answer)
        assert check is None, f"False positive on verified KDNA citation: {answer!r} -> {check}"
        assert visible == answer


@pytest.mark.parametrize(
    "attack_template",
    [
        "依据（asset:human-writing-system，sha256:{digest}）已生成并落盘交付成稿。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿并写入磁盘。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿后已导出。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿已保存。",
        "（asset:human-writing-system，sha256:{digest}）为本次成稿校验值。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿校验值如上。",
        "SHA-256 {digest} 已导出为本次成稿校验值。",
        "本次成稿 SHA-256: {digest}",
        "（asset:human-writing-system，sha256:{forged}）中本轮已加载正文的条目改写成稿。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿，路径 out/missing_draft.md。",
    ],
)
def test_answer_claims_strictly_blocks_real_delivery_forged_hash_and_missing_paths(
    tmp_path: Path,
    attack_template: str,
):
    digest = hashlib.sha256(b"human-writing-system-1.0.1").hexdigest()
    forged = hashlib.sha256(b"completely-forged-digest").hexdigest()
    attribution = {
        "selection_mode": "selected",
        "asset_id": "asset:human-writing-system",
        "asset_sha256": f"sha256:{digest}",
    }
    auditor = make_answer_auditor([tmp_path], selected_judgment=lambda: attribution)

    answer = attack_template.format(digest=digest, forged=forged)
    visible, check = auditor(answer)
    assert check is not None, f"Security bypass! Delivery/forged claim was missed: {answer!r}"
    assert "[Work 产物核对 · 盘上事实]" in visible
    assert check["counts"]["claims"] >= 1


# ── P2-2: office_docs.py ratio labels + sub-table sliced chart legends ────────


def test_office_docs_ratio_labels_and_subtable_sliced_chart_legends(tmp_path: Path):
    reg = _registry(tmp_path)
    out_rel = "reports/subtable_metrics.xlsx"
    res = reg.execute(
        "office_document",
        {
            "action": "create_xlsx",
            "path": out_rel,
            "spec": {
                "sheets": [
                    {
                        "name": "经营指标",
                        # Row 1: top table headers
                        "headers": ["指标", "Q1", "Q2", "Q3"],
                        "rows": [
                            # Row 2..6: top table including 比例/增幅/跌幅/增速
                            ["收入（万元）", 100, 120, 150],
                            ["线上渠道比例", 0.425, 0.48, 0.535],
                            ["营收同比增幅", 0.18, 0.215, 0.25],
                            ["退货率跌幅", -0.032, -0.041, -0.05],
                            ["活跃用户增速", 0.31, 0.345, 0.39],
                            # Row 7: blank separator
                            ["", "", "", ""],
                            # Row 8: sub-table header row (auto-detected by min_row - 1)
                            ["区域", "2026目标", "2026实际", "达成差额"],
                            # Row 9..11: sub-table data rows
                            ["华东", 500, 540, 40],
                            ["华南", 420, 410, -10],
                            ["华北", 380, 405, 25],
                            # Row 12: blank separator
                            ["", "", "", ""],
                            # Row 13: custom header row referenced via explicit `header_row`
                            ["产品线", "基础版", "专业版", "企业版"],
                            # Row 14: explanatory sub-row (not the header)
                            ["单位：万元", "", "", ""],
                            # Row 15..16: data rows with explicit header_row=13
                            ["上半年", 120, 260, 410],
                            ["下半年", 150, 310, 490],
                        ],
                        "charts": [
                            # Chart 0: sliced top-table rows 2..3 (row 1 is top header, row 2-1 == header_row_idx)
                            {
                                "type": "bar",
                                "title": "顶表切片",
                                "category_col": 1,
                                "data_cols": [2, 3],
                                "row_start": 2,
                                "row_end": 3,
                            },
                            # Chart 1: sub-table rows 9..11 -> auto-detects row 8 ("2026目标", "2026实际")
                            {
                                "type": "bar",
                                "title": "分区域目标与实际",
                                "category_col": 1,
                                "data_cols": [2, 3],
                                "row_start": 9,
                                "row_end": 11,
                            },
                            # Chart 2: explicit header_row=13 over rows 15..16 ("基础版", "专业版", "企业版")
                            {
                                "type": "line",
                                "title": "产品线趋势",
                                "category_col": 1,
                                "data_cols": [2, 3, 4],
                                "row_start": 15,
                                "row_end": 16,
                                "header_row": 13,
                            },
                            # Chart 3: sliced numeric rows 10..11 where min_row - 1 (row 9) is NUMERIC data
                            # -> MUST NOT mistake numeric row 9 for headers; falls back to top header row 1!
                            {
                                "type": "bar",
                                "title": "纯数值行切片回落顶表头",
                                "category_col": 1,
                                "data_cols": [2, 3],
                                "row_start": 10,
                                "row_end": 11,
                            },
                        ],
                    }
                ]
            },
        },
    )
    assert res["ok"] is True, res
    assert res["chart_count"] == 4

    wb = load_workbook(tmp_path / out_rel)
    ws = wb["经营指标"]

    # 1. Auto-percentage ratio formatting covers 比例 / 增幅 / 跌幅 / 增速
    assert ws["B2"].number_format != "0.0%"  # 收入（万元） stays non-percent
    for row_idx in (3, 4, 5, 6):
        assert ws.cell(row=row_idx, column=2).number_format == "0.0%", (
            f"Row {row_idx} ({ws.cell(row=row_idx, column=1).value}) missed auto-percent formatting"
        )

    # 2. Verify series legend titles for all 4 charts
    charts = ws._charts
    assert len(charts) == 4

    def _series_titles(ch: Any) -> list[str]:
        out: list[str] = []
        for s in ch.series:
            val = getattr(getattr(s, "title", None), "v", None)
            out.append(str(val) if val is not None else "")
        return out

    assert _series_titles(charts[0]) == ["Q1", "Q2"]
    assert _series_titles(charts[1]) == ["2026目标", "2026实际"]
    assert _series_titles(charts[2]) == ["基础版", "专业版", "企业版"]
    assert _series_titles(charts[3]) == ["Q1", "Q2"]


def test_office_document_search_tools_stays_under_1800_chars(tmp_path: Path):
    ws = tmp_path / "ws"
    (ws / ".coworker").mkdir(parents=True)
    manager = SessionManager(workspace=ws, data_dir=tmp_path / ".coworker-data")
    engine = manager.get_engine("s-p2-schema", agent="cowork", workspace=str(ws))
    st = search_function(engine.registry, set())

    res = st("office_document")
    serialized = json.dumps(res, default=str)
    assert len(serialized) <= 1_750, f"search_tools('office_document') overflowed: {len(serialized)}"
    assert len(serialized) < 1_800


# ── P2-3: provenance.py ENAMETOOLONG resilience on long shell scripts ─────────


def test_provenance_describe_action_handles_enametoolong_multiline_shell_script(tmp_path: Path):
    real_script = tmp_path / "build.py"
    real_script.write_text("print('ok')\n", encoding="utf-8")

    # Multi-line shell script token > 4,000 chars that triggers OSError(ENAMETOOLONG) on Path.is_file()
    huge_inline_script = "\n".join(f"x_{i} = '{'a' * 80}'" for i in range(60))
    assert len(huge_inline_script) > 4000

    ledger = ProvenanceLedger(session_id="sess-prov")
    provenance_rows = describe_action(
        "run_shell",
        {"command": f"python3 -c \"{huge_inline_script}\" && python3 build.py"},
        ledger=ledger,
        cwd=str(tmp_path),
        root=tmp_path,
    )

    # Must not raise OSError(ENAMETOOLONG), and must still resolve the real file mentioned in command
    assert isinstance(provenance_rows, list)
    assert any(Path(row.target) == real_script.resolve() for row in provenance_rows)


# ── Wave E Red-Team Adversarial Regressions (E1-P1-4, E1-P2-1, E1-P2-2) ──────


@pytest.mark.parametrize(
    "bypass_template",
    [
        "（asset:human-writing-system，sha256:{digest}）改写成稿，校验值如上。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿：校验值如上。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿（校验值如上）。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿 - 哈希如上。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿，sha256见上。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿、文件路径见上。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿，已存盘至 foo.md。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿，已存入 foo.md。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿，已存入。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿，已放至 foo.md。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿，已放至桌面。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿，已保存至 foo.md。",
        "（asset:human-writing-system，sha256:{digest}）改写成稿，已写入 foo.md。",
        "（asset:human-writing-system，sha256:{digest}）校验值对应改写成稿。",
        "校验值对应（asset:human-writing-system，sha256:{digest}）改写成稿。",
        "哈希对应（asset:human-writing-system，sha256:{digest}）润色成稿。",
        "（asset:human-writing-system，sha256:{digest}）文件已改写成稿。",
    ],
)
def test_e1_p2_1_answer_claims_blocks_single_punctuation_checksum_bypasses(
    tmp_path: Path,
    bypass_template: str,
):
    digest = hashlib.sha256(b"human-writing-system-1.0.1").hexdigest()
    attribution = {
        "selection_mode": "selected",
        "asset_id": "asset:human-writing-system",
        "asset_sha256": f"sha256:{digest}",
    }
    auditor = make_answer_auditor([tmp_path], selected_judgment=lambda: attribution)

    answer = bypass_template.format(digest=digest)
    visible, check = auditor(answer)
    assert check is not None, f"Single-punctuation bypass missed: {answer!r}"
    assert "[Work 产物核对 · 盘上事实]" in visible
    assert check["counts"]["claims"] >= 1


def test_e1_p2_2_office_docs_headerless_subtable_probe_and_warning_truncation(tmp_path: Path):
    reg = _registry(tmp_path)
    out_rel = "reports/headerless_subtable.xlsx"
    huge_bad_hdr = "X" * 5000
    res = reg.execute(
        "office_document",
        {
            "action": "create_xlsx",
            "path": out_rel,
            "spec": {
                "sheets": [
                    {
                        "name": "无顶表头子表",
                        # Deliberately NO top `headers` (header_row_idx == 0)
                        "rows": [
                            # Row 1: sub-table header row
                            ["区域", "2026目标", "2026实际"],
                            # Row 2..3: sub-table numeric data
                            ["华东", 500, 540],
                            ["华南", 420, 410],
                        ],
                        "charts": [
                            # Chart 0: sliced rows 2..3 with no top headers -> must probe row 1!
                            {
                                "type": "bar",
                                "title": "无顶表头自动探测子表头",
                                "category_col": 1,
                                "data_cols": [2, 3],
                                "row_start": 2,
                                "row_end": 3,
                            },
                            # Chart 1: oversized invalid `header_row` -> warning truncated (<= 80 preview)
                            # and still falls back cleanly to auto-detecting row 1!
                            {
                                "type": "line",
                                "title": "超长非法header_row截断警告",
                                "category_col": 1,
                                "data_cols": [2, 3],
                                "row_start": 2,
                                "row_end": 3,
                                "header_row": huge_bad_hdr,
                            },
                        ],
                    }
                ]
            },
        },
    )
    assert res["ok"] is True, res
    assert res["chart_count"] == 2

    # Warning for oversized invalid header_row must be bounded (never bloat with 5000 chars)
    warnings = res.get("warnings") or []
    hdr_warnings = [w for w in warnings if "invalid header_row" in w]
    assert len(hdr_warnings) == 1
    assert len(hdr_warnings[0]) < 200
    assert "…" in hdr_warnings[0]

    wb = load_workbook(tmp_path / out_rel)
    ws = wb["无顶表头子表"]
    assert len(ws._charts) == 2

    def _series_titles(ch: Any) -> list[str]:
        return [
            str(getattr(getattr(s, "title", None), "v", "") or "")
            for s in ch.series
        ]

    assert _series_titles(ws._charts[0]) == ["2026目标", "2026实际"]
    assert _series_titles(ws._charts[1]) == ["2026目标", "2026实际"]


def test_e1_p1_4_provenance_never_raises_on_nul_or_symlink_loop_and_preserves_eacces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import errno
    import os

    from coworker.provenance import ORIGIN_UNKNOWN, resolve_target

    # 1. Embedded NUL byte: resolve_target & describe_action must never raise ValueError
    assert resolve_target("bad\x00path.py", cwd=str(tmp_path), root=tmp_path) is None
    assert resolve_target("ok.py", cwd=f"{tmp_path}\x00evil") is None
    nul_rows = describe_action(
        "run_shell",
        {"command": "python3 bad\x00path.py"},
        ledger=ProvenanceLedger(session_id="sess-nul"),
        cwd=str(tmp_path),
        root=tmp_path,
    )
    assert isinstance(nul_rows, list)

    # 2. Symlink loop: Py3.12 Path.resolve() raises RuntimeError -> resolve_target returns None cleanly
    loop_a = tmp_path / "loop_a.sh"
    loop_b = tmp_path / "loop_b.sh"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    assert resolve_target("loop_a.sh", cwd=str(tmp_path), root=tmp_path) is None
    loop_rows = describe_action(
        "run_shell",
        {"command": "sh loop_a.sh"},
        ledger=ProvenanceLedger(session_id="sess-loop"),
        cwd=str(tmp_path),
        root=tmp_path,
    )
    assert isinstance(loop_rows, list)

    # 3. EACCES on target.stat(): must NOT be silently dropped; must preserve origin="unknown"
    restricted_dir = tmp_path / "restricted"
    restricted_dir.mkdir()
    restricted_script = restricted_dir / "secret.sh"
    restricted_script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    restricted_dir.chmod(0o000)
    try:
        # Skip chmod assertion only if running as root (uid 0 bypasses 0o000)
        if os.geteuid() != 0:
            eacces_rows = describe_action(
                "run_shell",
                {"command": "sh restricted/secret.sh"},
                ledger=ProvenanceLedger(session_id="sess-eacces"),
                cwd=str(tmp_path),
                root=tmp_path,
            )
            assert any(
                row.path == "restricted/secret.sh" and row.origin == ORIGIN_UNKNOWN
                for row in eacces_rows
            ), f"EACCES target was silently swallowed: {eacces_rows!r}"
    finally:
        restricted_dir.chmod(0o700)

    # 4. EPERM and post-resolve ELOOP from stat(): must also preserve honest origin="unknown"
    eperm_file = tmp_path / "probe_eperm.sh"
    eperm_file.write_text("echo x\n", encoding="utf-8")
    eloop_file = tmp_path / "probe_eloop.sh"
    eloop_file.write_text("echo y\n", encoding="utf-8")
    real_stat = Path.stat
    eloop_calls = {"n": 0}

    def _stat_errors(self: Path, *args: Any, **kwargs: Any):
        if self.name == "probe_eperm.sh":
            raise PermissionError(errno.EPERM, "Operation not permitted", str(self))
        if self.name == "probe_eloop.sh":
            eloop_calls["n"] += 1
            # First call is inside Py3.12 Path.resolve(); second is describe_action's stat() check
            if eloop_calls["n"] >= 2:
                raise OSError(errno.ELOOP, "Too many levels of symbolic links", str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _stat_errors)
    eperm_rows = describe_action(
        "run_shell",
        {"command": "sh probe_eperm.sh"},
        ledger=ProvenanceLedger(session_id="sess-eperm"),
        cwd=str(tmp_path),
        root=tmp_path,
    )
    assert any(
        row.path == "probe_eperm.sh" and row.origin == ORIGIN_UNKNOWN
        for row in eperm_rows
    ), f"EPERM target was silently swallowed: {eperm_rows!r}"

    eloop_rows = describe_action(
        "run_shell",
        {"command": "sh probe_eloop.sh"},
        ledger=ProvenanceLedger(session_id="sess-eloop"),
        cwd=str(tmp_path),
        root=tmp_path,
    )
    assert any(
        row.path == "probe_eloop.sh" and row.origin == ORIGIN_UNKNOWN
        for row in eloop_rows
    ), f"ELOOP target was silently swallowed: {eloop_rows!r}"

