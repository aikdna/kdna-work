"""**凭据遮蔽器／扫描器 ＋ 三条纪律闸门**进测试套（第 83 回合，2026-09-28）。

Owner 已裁（逐字）：**"暂时不换，这本来是临时密钥；可以涂掉，可以立规矩。"**
⇒ 本文件钉四件事（**全程不打印任何被匹配的内容**）：

  ① **两条负向**（遮蔽器有牙）：**占位/示例形状 ⇒ 记假阳性、不误报真命中**；
     **真形状的假样本 ⇒ 记真命中**；
  ② **只替换、不删行**：遮蔽后**行数一字不变**，且**行的其余部分原样**（只有那一段被换掉）；
  ③ **幂等**：**已经遮过的文本再扫一遍 ⇒ 不再命中**（否则每跑一次门都红）；
  ④ **三条纪律的闸门**：argv 面扫得动、日志面报两个数、扫描器输出里 `true_hits` 与 `false_positives` 分开。

⚠️ 本文件的样本**全部是自造的假串**（`sk-A1b2…` 这种），**不是任何真凭据**；
判据里也**只比较"判决词"与"计数"**，**从不把匹配到的字符串写进断言消息**。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
sys.path.insert(0, str(SCRIPTS))

import secret_mask  # noqa: E402


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / "secret_mask.py"), *args],
                          cwd=str(REPO), capture_output=True, text=True)


def test_negative_a_placeholder_shape_is_a_false_positive():
    """**负向 A**：形似但不是真凭据（占位/示例）⇒ **记假阳性**，**不许**误报真命中。"""

    sample = "api_key = " + "example-" + ("0" * 20) + "zz"
    verdicts = [secret_mask.classify(rule, m.group(0))
                for rule in secret_mask.RULES for m in rule.pattern.finditer(sample)]
    assert verdicts, "夹具不成立：占位样本没被任何锚定规则命中"
    assert "false_positive" in verdicts
    assert "true" not in verdicts


def test_negative_b_true_shaped_sample_is_a_true_hit():
    """**负向 B**：真形状的**假样本** ⇒ **记真命中**（两个方向都要有读数）。"""

    sample = "api_key = " + "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    verdicts = [secret_mask.classify(rule, m.group(0))
                for rule in secret_mask.RULES for m in rule.pattern.finditer(sample)]
    assert "true" in verdicts


def test_self_test_flags_both_directions():
    """闸门那条 `--self-test` 自己也要绿（它就是上面两条负向的命令行形态）。"""

    done = _run("--self-test")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "负向①" in done.stdout and "负向②" in done.stdout


def test_masking_replaces_only_the_span_and_keeps_every_line(tmp_path, monkeypatch):
    """**只替换那一段**：行数不变、前缀与后缀原样、**行内其它字符一个不改**。"""

    # **测试不许往真账里写**（第 84 回合补的 `SECRET_MASK_LEDGER` 覆盖点）。
    monkeypatch.setenv("SECRET_MASK_LEDGER", str(tmp_path / "ledger.jsonl"))
    target = tmp_path / "turn.log"
    secret = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    target.write_text(f"prefix BEFORE {secret} AFTER suffix\nsecond line\n", encoding="utf-8")
    before_lines = target.read_text(encoding="utf-8").splitlines()

    result = secret_mask.mask_files([target], who="test", dry=False)

    after_lines = target.read_text(encoding="utf-8").splitlines()
    assert result["masked_files"] == 1 and result["masked_lines"] == 1
    assert len(after_lines) == len(before_lines) == 2          # **不删行**
    assert after_lines[0].startswith("prefix BEFORE ") and after_lines[0].endswith(" AFTER suffix")
    assert after_lines[1] == "second line"
    assert secret_mask.PLACEHOLDER in after_lines[0]
    assert secret not in after_lines[0]                        # 那一段真的没了


def test_masking_is_idempotent(tmp_path, monkeypatch):
    """**幂等**：遮过之后再扫 ⇒ **不再命中**（否则每次跑门都会红）。"""

    monkeypatch.setenv("SECRET_MASK_LEDGER", str(tmp_path / "ledger.jsonl"))
    target = tmp_path / "turn2.log"
    target.write_text("k = " + "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2" + "\n", encoding="utf-8")
    secret_mask.mask_files([target], who="test", dry=False)
    assert [h for h in secret_mask.scan_file(target) if h["verdict"] == "true"] == []


def test_scan_reports_true_hits_and_false_positives_separately(tmp_path):
    """**纪律 (c)**：`--scan` 必须**分开报**两个数（"真命中／假阳性"不许混成一个）。"""

    target = tmp_path / "both.log"
    target.write_text(
        "a = " + "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2" + "\n"
        "b = " + "example-" + ("0" * 20) + "zz\n",
        encoding="utf-8",
    )
    done = _run("--scan", str(target))
    summary = json.loads((done.stdout or "{}")[: (done.stdout or "{}").find("}") + 1])
    assert summary["true_hits"] >= 1 and summary["false_positives"] >= 1


def test_the_three_rules_gate_runs_and_covers_argv_and_logs():
    """**三条纪律的闸门**跑得动，并且**argv 面与日志面都被它覆盖**（只读计数，不印内容）。"""

    done = subprocess.run([sys.executable, str(SCRIPTS / "check_credential_rules.py")],
                          cwd=str(REPO), capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "(a) argv 扫描" in done.stdout and "(b) 回合日志" in done.stdout and "(c) 扫描器两个数" in done.stdout
    assert "真命中 0" in done.stdout          # 今天手上那 83 份回合日志：真命中已归零


def test_the_ledger_never_records_content():
    """账里**只许**有 时间／谁／文件／行／规则／动作 —— **不许**出现被遮的内容、前缀或长度。"""

    import re

    ledger = SCRIPTS / "secret-mask-ledger.jsonl"
    if not ledger.exists():
        return
    for line in ledger.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        assert set(row) == {"at", "who", "file", "line", "rule", "action"}, row.keys()
        assert re.fullmatch(r"[a-z_]+", row["rule"])
        assert isinstance(row["line"], int) and row["line"] > 0
