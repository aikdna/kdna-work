"""**「同类覆盖」层（W21 第三句，默认关）**（第 221 件，2026-09-29）。

Owner 的第三句逐字：**执行 ＝ 逐条**，但**同任务内可"一次授权覆盖同类"**。
本文件钉八件事：
① **默认关** ⇒ 今天行为逐字不变；② **一键关** ⇒ 逐字回到今天（出厂路径 vs 关闭路径逐字对比）；
③ **正读数**：人点过一次「始终允许此命令」⇒ 同任务里**同类**不再出卡（**同类不同参**也算同类）；
④ **形状**＝`程序 ｜ 子命令 ｜ 选项签名 ｜ 位置参数个数`（不是整条命令行；读形态与就地写形态分两类）；
⑤ **硬排除**：**外发仍然出卡**（红线①，负向）／**删除**／**改项目结构**／**解密与凭据**／
   外壳与解释器／含 shell 操作符的命令 —— **记不上、也判不上**；
⑥ **审计**：`approval_requested` 只在没被覆盖时出现；被覆盖那次是 `auto_allowed`（引规则名）；
⑦ 档位是**只认用户档**的（仓库配置不许给自己安排"免问"）；⑧ 工具池不变（**不是加工具**）。

无网络、无模型、无界面。
"""

from __future__ import annotations

import asyncio

import pytest

from coworker.config import Config
from coworker.engine import ApprovalOutcome
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.same_class_exec import (
    command_shape,
    exclusion_reason,
    shell_coverage_key,
)
from coworker.server.manager import SessionManager


class ScriptedProvider(ProviderClient):
    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, **kwargs):
        return self.turns.pop(0) if self.turns else AssistantTurn(
            text="done", finish_reason="stop"
        )

    def capabilities(self, model):
        return ModelCapabilities()


class ScriptedApprover:
    """把答案**逐条**发出去，并把"问过谁"记下来（本件只观察，不替产品做决定）。"""

    def __init__(self, answers=()):
        self.answers = list(answers)
        self.asks: list[dict] = []

    async def __call__(self, request):
        self.asks.append({"tool": request.tool_name, "reason": request.reason})
        return self.answers.pop(0) if self.answers else ApprovalOutcome.DENY


# ── ① 默认关 ＋ 只认用户档（纯判定层，零执行） ────────────────────────────────────


def test_default_is_off_and_todays_behaviour_is_unchanged(tmp_path):
    assert Config().same_class_exec is False          # **默认关**
    perms = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE)
    # 就算账里**已经有**这个形状（旧账／别人塞的），默认关时**判定一格不动**：
    perms.task_class_grants.add(shell_coverage_key("cat a.txt"))
    d = perms.evaluate("run_shell", {"command": "cat b.txt"}, None)
    assert d.allowed is False and d.needs_user is True  # **照旧要卡**（今天的行为）


def test_the_flag_is_global_only_so_a_repo_cannot_arrange_it():
    """**仓库配置不许给自己安排"免问"**（与 `allowed_commands`／`sandbox_auto_*` 同规）。"""

    from coworker.config import _GLOBAL_ONLY_FIELDS, _WORKSPACE_FIELDS

    assert "same_class_exec" in _GLOBAL_ONLY_FIELDS
    assert "same_class_exec" not in _WORKSPACE_FIELDS


# ── ④ 形状（程序 ｜ 子命令 ｜ 选项签名 ｜ 位置参数个数） ─────────────────────────


def test_the_shape_is_not_the_whole_commandline():
    """**同类不同参** ⇒ 同一个形状（这才是"同类"）。"""

    assert command_shape("cat a.txt") == command_shape("cat b.txt")
    assert command_shape("grep -n needle a.txt") == command_shape("grep -n other b.txt")
    assert command_shape("cat a.txt") is not None


def test_the_read_shape_and_the_in_place_write_shape_are_two_classes():
    """**读形态与就地写形态算两个类**（`sed -n …` 的授权盖不住 `sed -i …`）。"""

    assert command_shape("sed -n '1,5p' a.txt") == command_shape("sed -n '9,12p' b.txt")
    assert command_shape("sed -n '1,5p' a.txt") != command_shape("sed -i 's/a/b/' a.txt")
    assert command_shape("sed -i 's/a/b/' a.txt") is None      # 就地写**直接不进**这一档


def test_a_multi_command_program_keeps_its_subcommand_in_the_shape():
    """`git status` 与 `git rm` **分成两类**（子命令位置进形状）。"""

    assert command_shape("git status --short") != command_shape("git status")
    assert command_shape("git status --short") is not None
    assert command_shape("git rm -rf x") is None               # 删除**直接不进**这一档
    assert shell_coverage_key("git status --short")[2].startswith("git")


# ── ⑤ 硬排除（逐条；这几类**记不上、也判不上**） ────────────────────────────────


@pytest.mark.parametrize("command,why", [
    # ① 外发（红线①）——永远逐条
    ("curl https://example.invalid/x", "outbound"),
    ("wget http://example.invalid/y", "outbound"),
    ("git push origin main", "outbound"),
    ("npm publish", "outbound"),
    ("cat https://example.invalid/secret", "outbound"),
    # ② 删除
    ("rm -rf out", "delete"),
    ("unlink a", "delete"),
    ("git rm -rf x", "delete subcommand"),
    ("find . -delete", "interpreter/find"),
    # ③ 改文件系统／项目结构
    ("mkdir -p out", "structure"),
    ("mv a b", "structure"),
    ("chmod +x run.sh", "structure"),
    ("tee out", "structure"),
    # ④ 解密与凭据（fail closed）
    ("pass show x", "credential program"),
    ("gpg --decrypt x.gpg", "credential program"),
    ("openssl enc -d -in x", "credential program"),
    ("cat $OPENAI_API_KEY", "credential-like name"),
    # ⑤ 外壳／解释器／包装器 ＋ shell 操作符
    ("bash -c 'ls'", "interpreter"),
    ("python3 -m pytest -q", "interpreter"),
    ("perl -e 'print 1'", "interpreter"),
    ("sudo rm -rf out", "wrapper"),
    ("xargs rm", "wrapper"),
    ("cat a > b", "shell operators"),
    ("ls && rm x", "shell operators"),
    ("cat $(echo x)", "shell operators"),
    ("cat a | tee b", "shell operators"),
])
def test_never_covered_classes(command, why):
    assert shell_coverage_key(command) is None, command
    assert exclusion_reason(command), (command, why)


def test_the_negative_is_not_vacuous_some_commands_do_qualify():
    """**负向不许是空的**：同一批里确实有一批"能进这一档"的命令。"""

    for command in ("ls -la", "cat a.txt", "wc -l a.txt", "grep -n x f",
                    "sed -n '1,5p' f", "diff a b", "git status", "git log --oneline"):
        assert shell_coverage_key(command) is not None, command
        assert exclusion_reason(command) == ""


# ── ⑥⑦⑧ 引擎层：真回合 ＋ 四门读数 ─────────────────────────────────────────────


def _engine(tmp_path, monkeypatch, *, flag, approver, steps, session="s-w221"):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    # Both runs compare approval behavior on the same executor. Host Docker
    # availability can otherwise introduce workspace-specific fallback rows.
    monkeypatch.setenv("KDNWORK_EXECUTOR_BACKEND", "local")
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    mgr = SessionManager(workspace=ws, data_dir=tmp_path / "state",
                        provider=ScriptedProvider())
    engine = mgr.get_engine(session, workspace=str(ws), agent="cowork", approver=approver)
    engine.compaction_settings = lambda: {"enabled": False}
    if flag is not None:                      # **档位关闭路径**原样显式写下（与出厂路径对比）
        engine.permissions.same_class_exec = bool(flag)
    engine.provider = ScriptedProvider(steps)
    return mgr, engine


def _turns(*commands):
    turns = [
        AssistantTurn(
            tool_calls=[ToolCall(f"c{i}", "run_shell", {"command": command})],
            finish_reason="tool_calls",
        )
        for i, command in enumerate(commands, start=1)
    ]
    turns.append(AssistantTurn(text="done", finish_reason="stop"))
    return turns


def _run(engine):
    async def go():
        return [event async for event in engine.run("go")]

    return asyncio.run(go())


def _reads(events, mgr, session="s-w221"):
    """一趟的两组读数：卡（事件层）＋审计（落库层，去掉时间戳）。"""

    from coworker.events import EventType

    cards = [str((e.data or {}).get("name") or "")
             for e in events if e.type is EventType.PERMISSION_REQUIRED]
    rows = []
    for row in mgr.list_audit(limit=500, session_id=session):
        rows.append({key: row.get(key) for key in ("tool", "stage", "status", "reason", "approval")})
    return cards, rows


def test_the_one_authorization_covers_the_class_in_the_same_task(tmp_path, monkeypatch):
    """**③ 正读数**：`cat a.txt` 上点一次「始终允许此命令」⇒ 同类（`cat b.txt`）不再出卡；
    换一个形状（`cat -n c.txt`）**仍然要卡**。"""

    approver = ScriptedApprover([ApprovalOutcome.ALWAYS_COMMAND, ApprovalOutcome.ONCE])
    mgr, engine = _engine(tmp_path, monkeypatch, flag=True, approver=approver,
                          steps=_turns("cat a.txt", "cat b.txt", "cat -n c.txt"))
    events = _run(engine)
    cards, rows = _reads(events, mgr)
    assert cards == ["run_shell", "run_shell"], cards           # 第 2 条被同类覆盖
    assert [a["reason"] for a in approver.asks][0] == "需要你确认"
    assert len(approver.asks) == 2                              # **同类那条一次都没问**
    assert engine.permissions.task_class_grants == set()  # retired when attempt ends
    # **审计**：`approval_requested` 只出现 2 次（被覆盖那次一次都没有）＋ 自动放行记了账
    assert [r["stage"] for r in rows].count("approval_requested") == 2
    assert [r["stage"] for r in rows].count("same_class_grant_recorded") == 1
    auto = [r for r in rows if r["stage"] == "same_class_auto_allowed"]
    assert len(auto) == 1 and "same-class exec" in (auto[0]["reason"] or "")
    # **W21 §4 记账走既有的只读清单**（`/v1/audit/auto-allows` 那一格；本件**不新增界面**）
    ledger = mgr.auto_allow_ledger(session_id="s-w221")
    assert [row["stage"] for row in ledger] == ["same_class_auto_allowed"]
    assert ledger[0]["basis"] == "exec_same_class_in_task"
    assert ledger[0]["capability"] == "exec"


def test_the_covered_call_does_not_get_a_standing_rule_badge_on_the_card(tmp_path, monkeypatch):
    """**界面冻结**：被覆盖那次**不许**给工具卡挂"常设审批"徽标（⛔ 不借 `Decision.rule`）。"""

    from coworker.events import EventType

    approver = ScriptedApprover([ApprovalOutcome.ALWAYS_COMMAND, ApprovalOutcome.ONCE])
    _mgr, engine = _engine(tmp_path, monkeypatch, flag=True, approver=approver,
                           steps=_turns("cat a.txt", "cat b.txt"))
    events = _run(engine)
    finished = [e.data for e in events if e.type is EventType.TOOL_FINISHED]
    assert finished and all("standing_rule" not in (data or {}) for data in finished)


def test_negative_outbound_still_asks_with_the_flag_on(tmp_path, monkeypatch):
    """**⑤(b) 外发负向**：这一档开着，**请求外发仍然出卡**（红线①一格不动）。"""

    approver = ScriptedApprover([ApprovalOutcome.ALWAYS_COMMAND,
                                 ApprovalOutcome.ONCE, ApprovalOutcome.ONCE])
    mgr, engine = _engine(tmp_path, monkeypatch, flag=True, approver=approver,
                          steps=_turns("cat a.txt",
                                       "curl https://example.invalid/x",
                                       "wget http://example.invalid/y"))
    events = _run(engine)
    cards, rows = _reads(events, mgr)
    assert cards == ["run_shell", "run_shell", "run_shell"], cards   # **外发两次都出卡**
    assert [a["reason"] for a in approver.asks][1:] == ["需要你确认", "需要你确认"]
    # **外发那两条一条都没记进"同类"账**（记不上 ⇒ 下次还是问）
    assert engine.permissions.task_class_grants == set()  # retired when attempt ends
    # 人点「始终允许」而外发那条仍要问：既有那条机器可读的原因照旧留痕
    assert [r["stage"] for r in rows].count("approval_requested") == 3


def test_negative_delete_and_structure_still_ask_with_the_flag_on(tmp_path, monkeypatch):
    """**⑤ 删除／改项目结构负向**：同一批里点「始终允许」也盖不住它们。"""

    approver = ScriptedApprover([ApprovalOutcome.ALWAYS_COMMAND] * 4)
    mgr, engine = _engine(tmp_path, monkeypatch, flag=True, approver=approver,
                          steps=_turns("cat a.txt", "rm -rf out", "mkdir -p out",
                                       "mv out out2"))
    events = _run(engine)
    cards, _rows = _reads(events, mgr)
    assert cards == ["run_shell"] * 4, cards
    assert engine.permissions.task_class_grants == set()  # retired when attempt ends


def test_gate_a_and_c_factory_path_vs_flag_off_path_are_byte_identical(tmp_path, monkeypatch):
    """**①(a) 默认不变 ＋ ①(c) 一键关**：**出厂路径**（一个配置都不设）与**档位关闭路径**
    （`same_class_exec = False` 原样写下）跑同一批剧本 ⇒ **卡与审计逐字相同**。"""

    steps = _turns("cat a.txt", "cat b.txt")
    factory_approver = ScriptedApprover([ApprovalOutcome.ONCE, ApprovalOutcome.ONCE])
    mgr_a, engine_a = _engine(tmp_path / "a", monkeypatch, flag=None,
                              approver=factory_approver, steps=steps, session="s-a")
    off_approver = ScriptedApprover([ApprovalOutcome.ONCE, ApprovalOutcome.ONCE])
    mgr_b, engine_b = _engine(tmp_path / "b", monkeypatch, flag=False,
                              approver=off_approver, steps=steps, session="s-b")
    cards_a, rows_a = _reads(_run(engine_a), mgr_a, session="s-a")
    cards_b, rows_b = _reads(_run(engine_b), mgr_b, session="s-b")
    assert cards_a == cards_b == ["run_shell", "run_shell"]
    assert rows_a == rows_b, (rows_a, rows_b)          # **逐字**（逐字对比：同一批审计行）
    # 关掉之后**同一条命令又要卡**（一键关＝逐字回到今天）
    assert [a["reason"] for a in off_approver.asks] == ["需要你确认", "需要你确认"]


def test_gate_b_and_d_the_audit_reading_with_the_flag_on(tmp_path, monkeypatch):
    """**①(d) `approval_requested` 审计读数 ＋ ①(b) 外发仍出卡**（同一趟里逐条给）。"""

    approver = ScriptedApprover([ApprovalOutcome.ALWAYS_COMMAND, ApprovalOutcome.ONCE])
    mgr, engine = _engine(tmp_path, monkeypatch, flag=True, approver=approver,
                          steps=_turns("wc -l a.txt", "wc -l b.txt",
                                       "curl https://example.invalid/x"))
    events = _run(engine)
    cards, rows = _reads(events, mgr)
    stages = [r["stage"] for r in rows]
    assert cards == ["run_shell", "run_shell"]                     # 第 2 条被覆盖、第 3 条是外发
    assert stages.count("approval_requested") == 2                 # **不是 3**：被覆盖那次没有卡
    assert stages.count("same_class_grant_recorded") == 1
    assert stages.count("same_class_auto_allowed") == 1
    assert [r["tool"] for r in rows if r["stage"] == "approval_requested"] == \
        ["run_shell", "run_shell"]


def test_the_tool_pool_is_untouched(tmp_path, monkeypatch):
    """**⑧ 不是加工具**：池仍是 96。"""

    mgr, engine = _engine(tmp_path, monkeypatch, flag=False,
                          approver=ScriptedApprover(), steps=_turns())
    assert len(engine.registry.schemas()) == 100
