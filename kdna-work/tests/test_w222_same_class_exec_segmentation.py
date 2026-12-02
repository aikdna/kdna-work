"""**「同类覆盖」判定做对（第 222 件）**：剥 `cd <dir>` 前缀 ＋ `&&`／`;` 分段 ＋ `|`／重定向仍逐条。

**为什么有这件**：第 221 件那档**安全语义是对的**，但**真实轨迹上≈0 收益** —— 第 218 件那趟 R1 的
31 条 `run_shell` 里 **30 条**是 `cd <工作区> && <真命令>`（+ 大量 `|`／`2>/dev/null`），旧判定
"见操作符就 fail closed" 把**整条**永远判成逐条。本件只加**判定能力**（剥前缀／分段），
**⛔ 排除表一个字没放松**：

① `cd <dir>` 只改工作目录 ⇒ **剥掉后只判真实命令**，**dir 记进审计**；
② `&&`／`;` 链**分段判定**，任一段碰排除类 ⇒ 整条逐条；
③ `|`／`>`／`>>`／`<`／单独的 `&`／`` ` ``／`$(`／`(`／`||` ⇒ **整条逐条**（原因分开报）；
④ 四条负向（删除／外发／结构／凭据）＋ `|` 负向在**真实回合**里仍然出卡；一键关逐字回今天；
⑤ **机器钉子**：真实轨迹那 31 条的可覆盖条数与原因分布（改前 1/31 ⇒ 改后 3/31）。

无网络、无模型、无界面。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from coworker.engine import ApprovalOutcome
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.same_class_exec import (
    coverage_detail,
    exclusion_reason,
    shell_coverage_key,
)
from coworker.server.manager import SessionManager

WS = "/tmp/ws"


class ScriptedProvider(ProviderClient):
    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, **kwargs):
        return self.turns.pop(0) if self.turns else AssistantTurn(
            text="done", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


class ScriptedApprover:
    def __init__(self, answers=()):
        self.answers = list(answers)
        self.asks: list[str] = []

    async def __call__(self, request):
        self.asks.append(request.reason)
        return self.answers.pop(0) if self.answers else ApprovalOutcome.DENY


# ── ① 剥 `cd <dir>` 前缀 ──────────────────────────────────────────────────────


def test_the_cd_prefix_is_stripped_and_only_the_real_command_is_judged():
    detail = coverage_detail(f"cd {WS} && cat a.txt")
    assert detail is not None
    assert detail.cwd == WS                       # **dir 记进审计**
    assert detail.segments == ("cat a.txt",)      # **只判它后面的真实命令**
    assert detail.shape == coverage_detail("cat a.txt").shape   # 前缀不进形状（同类）
    # 同类不同参 ⇒ 同一个键
    assert shell_coverage_key(f"cd {WS} && cat a.txt") == shell_coverage_key(f"cd {WS} && cat b.txt")
    # Syntax shapes are diagnostics only; authorization tests below and in
    # test_same_class_exec_scope bind actual cwd, workspace and attempt identity.


def test_a_bare_cd_or_an_unparsable_cd_is_not_covered():
    assert shell_coverage_key("cd /tmp/ws") is None            # 没有真命令
    assert shell_coverage_key("cd a b && cat x") is None       # 认不出（多参数）⇒ fail closed


# ── ② `&&`／`;` 分段判断 ──────────────────────────────────────────────────────


def test_a_chain_is_judged_segment_by_segment():
    good = coverage_detail(f"cd {WS} && echo a && sed -n '1,5p' f && cat x")
    assert good is not None and good.segments == ("echo a", "sed -n '1,5p' f", "cat x")
    assert good.shape == "echo|-|-|1 && sed|-|-n|2 && cat|-|-|1"
    # 段数／各段形态都进同一个键（不同链 ≠ 同类）
    assert shell_coverage_key(f"cd {WS} && echo a") != shell_coverage_key(f"cd {WS} && echo a && cat x")
    # `;` 与 `&&` 一样是"顺序执行"⇒ 同样分段
    assert coverage_detail(f"cd {WS} && echo a; cat x") is not None


@pytest.mark.parametrize("command,reason", [
    (f"cd {WS} && cat a; rm b", "segment[1]: delete"),
    (f"cd {WS} && ls; mkdir out", "segment[1]: structure"),
    # 外发那条由**整条级**判据先命中（与 `permissions` 同一处实现）⇒ 原因就叫 `outbound`
    (f"cd {WS} && ls && curl https://x", "outbound"),
    (f"cd {WS} && ls && gpg -d f", "segment[1]: credential"),
    (f"cd {WS} && ls && python3 x.py", "segment[1]: interpreter"),
])
def test_one_bad_segment_makes_the_whole_chain_per_item(command, reason):
    """**任一段**碰排除类 ⇒ **整条**逐条（⛔ 不做"部分覆盖"），并且原因点到段号。"""

    assert shell_coverage_key(command) is None
    assert exclusion_reason(command) == reason


# ── ③ 管道／重定向／`&`／`||`／替换／分组 仍**整条逐条**（原因分开报） ────────────


@pytest.mark.parametrize("command,reason", [
    (f"cd {WS} && grep -rn x . | head -3", "pipe"),
    (f"cd {WS} && ls -l 2>/dev/null", "redirect"),
    (f"cd {WS} && ls > out", "redirect"),
    (f"cd {WS} && ls < in", "redirect"),
    (f"cd {WS} && sleep 1 & ls", "background_amp"),
    (f"cd {WS} && ls || echo no", "pipe"),
    (f"cd {WS} && echo $(date)", "substitution"),
    (f"cd {WS} && echo `date`", "substitution"),
    (f"cd {WS} && (ls)", "grouping"),
    (f"cd {WS} && {{ ls; }}", "grouping"),
])
def test_operators_other_than_chain_separators_stay_per_item(command, reason):
    assert shell_coverage_key(command) is None
    assert exclusion_reason(command) == reason


@pytest.mark.parametrize("command,reason", [
    # ⚠️ 这几条是**真实那一趟（第 222 件 R1）抓出来的洞**：分段判定上线后，循环会被切成
    # `for …`／`do …`／`done` 三段，而关键字当时不在排除表里 ⇒ **循环体里的 `rm -rf` 会跟只读循环同形**。
    (f"cd {WS} && for f in a b; do grep -n x $f; done", "segment[0]: shell_keyword"),
    (f"cd {WS} && for f in a b; do rm -rf $f; done", "segment[0]: shell_keyword"),
    (f"cd {WS} && if true; then ls; fi", "segment[0]: shell_keyword"),
    (f"cd {WS} && while true; do ls; done", "segment[0]: shell_keyword"),
    (f"cd {WS} && ls && do x", "segment[1]: shell_keyword"),
])
def test_shell_keywords_are_never_coverable(command, reason):
    """**shell 关键字（`for`／`do`／`done`／`if`／`while`…）整类逐条** —— 语法不是程序，判不了。"""

    assert shell_coverage_key(command) is None
    assert exclusion_reason(command) == reason


def test_a_read_only_loop_and_an_rm_loop_can_never_share_a_class():
    """**同一个洞的负向**：**只读循环** 与 **`rm` 循环** 都**不可覆盖**（⇒ 不可能同形）。"""

    read_only = f"cd {WS} && for f in a b; do grep -n x $f; done"
    deleting = f"cd {WS} && for f in a b; do rm -rf $f; done"
    assert shell_coverage_key(read_only) is None
    assert shell_coverage_key(deleting) is None


def test_the_exclusion_lists_were_not_relaxed():
    """**⛔ 排除表一个字没放松**（第 222 件只加判定能力）。"""

    from coworker.same_class_exec import (
        CREDENTIAL_PROGRAMS,
        DELETE_PROGRAMS,
        DELETE_TOKENS,
        INTERPRETER_PROGRAMS,
        ENV_PROGRAMS,
        SHELL_KEYWORDS,
        STRUCTURE_PROGRAMS,
    )

    assert {"rm", "rmdir", "unlink", "shred"} <= DELETE_PROGRAMS
    assert {"cp", "mv", "mkdir", "chmod", "tee", "dd", "patch"} <= STRUCTURE_PROGRAMS
    assert {"pass", "gpg", "openssl", "security", "age", "sops"} <= CREDENTIAL_PROGRAMS
    assert {"bash", "sh", "python3", "perl", "node", "awk", "find", "xargs",
            "sudo", "env"} <= INTERPRETER_PROGRAMS
    assert {"rm", "delete", "clean", "prune", "unlink"} <= DELETE_TOKENS
    assert {"cd", "export", "unset", "source", ".", "set", "pushd"} <= ENV_PROGRAMS
    assert {"for", "do", "done", "if", "then", "fi", "while", "case", "esac"} <= SHELL_KEYWORDS


# ── ④⑤ 引擎层：正读数／四条负向／`|` 负向／一键关／审计 ─────────────────────────


def _engine(tmp_path, monkeypatch, *, flag, approver, steps, session="s-w222"):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    mgr = SessionManager(workspace=ws, data_dir=tmp_path / "state", provider=ScriptedProvider())
    engine = mgr.get_engine(session, workspace=str(ws), agent="cowork", approver=approver)
    engine.compaction_settings = lambda: {"enabled": False}
    if flag is not None:
        engine.permissions.same_class_exec = bool(flag)
    engine.provider = ScriptedProvider(steps)
    return mgr, engine


def _turns(*commands):
    turns = [
        AssistantTurn(tool_calls=[ToolCall(f"c{i}", "run_shell", {"command": command})],
                      finish_reason="tool_calls")
        for i, command in enumerate(commands, start=1)
    ]
    turns.append(AssistantTurn(text="done", finish_reason="stop"))
    return turns


def _run(engine):
    async def go():
        return [event async for event in engine.run("go")]

    return asyncio.run(go())


def _cards(events):
    from coworker.events import EventType

    return [str((e.data or {}).get("name") or "")
            for e in events if e.type is EventType.PERMISSION_REQUIRED]


def _rows(mgr, session="s-w222"):
    return [{key: row.get(key) for key in ("tool", "stage", "status", "reason")}
            for row in mgr.list_audit(limit=500, session_id=session)]


def _auto_payloads(mgr, session="s-w222"):
    """只读：`same_class_auto_allowed` 那几行的 `result_preview` 解出来的载荷。"""

    out = []
    for row in mgr.list_audit(limit=500, session_id=session):
        if row.get("stage") != "same_class_auto_allowed":
            continue
        try:
            out.append(json.loads(row.get("result_preview") or "{}"))
        except json.JSONDecodeError:
            out.append({})
    return out


def test_the_real_trajectory_shape_now_covers_cd_prefixed_reads(tmp_path, monkeypatch):
    """**正读数（真实轨迹那一种形态）**：`cd <ws> && sed -n …` 点一次「始终允许此命令」⇒
    同形的 `cd <ws> && sed -n …`（换个文件/区间）**不再出卡**；换形状的命令**仍然出卡**。"""

    approver = ScriptedApprover([ApprovalOutcome.ALWAYS_COMMAND, ApprovalOutcome.ONCE])
    mgr, engine = _engine(tmp_path, monkeypatch, flag=True, approver=approver,
                          steps=_turns('cd . && sed -n "150,200p" a.py',
                                       'cd . && sed -n "70,90p" b.py',
                                       'cd . && sed -e "s/a/b/" c.py'))
    events = _run(engine)
    assert _cards(events) == ["run_shell", "run_shell"]        # 第 2 条被同类覆盖
    assert len(approver.asks) == 2
    # **审计**：`(shape, rule)` 都在；**被剥掉的 `cd <dir>` 记进审计**；真实命令段也留档
    auto = _auto_payloads(mgr)
    assert len(auto) == 1
    payload = auto[0]
    assert payload["shape"] == 'sed|-|-n|2'
    assert payload["rule"] == 'same-class exec: sed|-|-n|2'
    assert payload["cwd"] == "."
    assert payload["segments"] == ['sed -n "70,90p" b.py']


@pytest.mark.parametrize("command", [
    "cd . && rm -rf out",              # 删除
    "cd . && curl https://example.invalid/x",   # 外发（红线①）
    "cd . && chmod +x run.sh",         # 改项目结构
    "cd . && mv a b",                  # 改项目结构
    "cd . && pass show x",             # 凭据
    "cd . && gpg --decrypt x.gpg",     # 解密
    "cd . && grep -rn x . | head -3",  # 管道
    "cd . && ls -l 2>/dev/null",       # 重定向
])
def test_the_negatives_still_ask_after_a_same_class_authorization(tmp_path, monkeypatch, command):
    """**四条负向 ＋ `|`／重定向负向**：**先让同一批里有一条被授权**，这些**照样出卡**。"""

    # **⛔ 第二条一律拒**：既证明"仍然出卡"，又保证**一次都不会真跑**（外发那条因此从没连出去）。
    approver = ScriptedApprover([ApprovalOutcome.ALWAYS_COMMAND, ApprovalOutcome.DENY])
    _mgr, engine = _engine(tmp_path, monkeypatch, flag=True, approver=approver,
                           steps=_turns("cd . && cat a.txt", command))
    events = _run(engine)
    assert _cards(events) == ["run_shell", "run_shell"], command
    assert len(approver.asks) == 2
    assert engine.permissions.task_class_grants == set()  # retired when attempt ends


def test_one_key_off_is_still_byte_identical_for_cd_prefixed_commands(tmp_path, monkeypatch):
    """**一键关逐字回今天**：出厂路径 vs 档位关闭路径，跑 `cd <ws> && …` 同一批 ⇒ 卡与审计逐字相同。"""

    steps = _turns("cd . && cat a.txt", "cd . && cat b.txt")
    factory_approver = ScriptedApprover([ApprovalOutcome.ONCE, ApprovalOutcome.ONCE])
    mgr_a, engine_a = _engine(tmp_path / "a", monkeypatch, flag=None,
                              approver=factory_approver, steps=steps, session="s-a")
    off_approver = ScriptedApprover([ApprovalOutcome.ONCE, ApprovalOutcome.ONCE])
    mgr_b, engine_b = _engine(tmp_path / "b", monkeypatch, flag=False,
                              approver=off_approver, steps=steps, session="s-b")
    cards_a = _cards(_run(engine_a))
    rows_a = _rows(mgr_a, "s-a")
    cards_b = _cards(_run(engine_b))
    rows_b = _rows(mgr_b, "s-b")
    assert cards_a == cards_b == ["run_shell", "run_shell"]
    assert rows_a == rows_b


def test_a_permission_engine_never_covers_an_unjudged_chain(tmp_path):
    """纯判定层：含管道的链**即使账里有同形状**也不会被放行（fail closed）。"""

    perms = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE,
                             same_class_exec=True)
    perms.task_class_grants.add(shell_coverage_key("cd . && cat a.txt"))
    d = perms.evaluate("run_shell", {"command": "cd . && cat a.txt | head"}, None)
    assert d.allowed is False and d.needs_user is True


# ── ⑤ 真实轨迹钉子（改前 1/31 ⇒ 改后 3/31；原因分布） ─────────────────────────────


def test_the_real_trajectory_reading_is_pinned():
    """**机器钉子**：第 218 件那趟 R1 的真实 31 条 `run_shell`，改后可覆盖 **3/31**、
    `ls|-|-la|0`／`sed|-|-n|2`／那条 `echo…&&sed…` 链；剩下 28 条的**原因分布**
    ＝`redirect 15`／`pipe 11`／`interpreter 2`（**这就是下一件的靶子**）。"""

    path = Path(__file__).resolve().parents[2] / "bench/harness-parity/results-ours-w218-R1-denoised.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    commands: list[str] = []
    for row in payload["rows"]:
        for step in row.get("trace") or []:
            if step.get("tool") != "run_shell":
                continue
            commands.append(str(json.loads(step.get("args_text") or "{}").get("command", "")))
    assert len(commands) == 31
    covered = [c for c in commands if shell_coverage_key(c) is not None]
    assert len(covered) == 3
    shapes = sorted({shell_coverage_key(c)[2] for c in covered})
    assert "ls|-|-la|0" in shapes and "sed|-|-n|2" in shapes
    tally: dict[str, int] = {}
    for command in commands:
        if shell_coverage_key(command) is None:
            reason = exclusion_reason(command)
            tally[reason] = tally.get(reason, 0) + 1
    assert tally == {"redirect": 15, "pipe": 11, "interpreter": 2}, tally


def test_the_w222_real_run_replay_keeps_the_same_reading_after_the_keyword_fix():
    """**真跑那一趟（`results-ours-w222-R1-sameclass.json`）自己的 38 条 `run_shell` 回放**。

    ⚠️ 那一趟是**判定还带"关键字洞"时跑的**（洞由那一趟自己抓出来；本件当场堵上）。这里用
    **修好后的判定**回放**同一批命令**，证明：**堵洞不改这一趟的读数** —— 那条 `for …; do …; done`
    是它那个形状的**第一次**出现（本来就出卡），所以 **卡数仍是 36、被覆盖的仍是 6 条**
    （全是 `sed -n`／`grep -n` 的重复），可覆盖条数 11 → **10**（少掉的正是那个循环）。
    """

    path = Path(__file__).resolve().parents[2] / "bench/harness-parity/results-ours-w222-R1-sameclass.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    commands: list[str] = []
    for row in payload["rows"]:
        for step in row.get("trace") or []:
            if step.get("tool") != "run_shell":
                continue
            commands.append(str(json.loads(step.get("args_text") or "{}").get("command", "")))
    assert len(commands) == 38
    coverable = [c for c in commands if shell_coverage_key(c) is not None]
    assert len(coverable) == 10                                  # 11 − 1（那个循环）
    shapes = sorted({shell_coverage_key(c)[2] for c in coverable})
    assert shapes == ["grep|-|-n|2", "ls|-|-la|0", "sed|-|-n|2", "wc|-|-l|3 && sed|-|-n|2"]
    # 产品意图臂的确定性推演：首次见到的形状出卡、同形不出卡、不可覆盖的每条都出卡
    granted: set[str] = set()
    shell_cards = covered = 0
    for command in commands:
        key = shell_coverage_key(command)
        if key is None:
            shell_cards += 1
            continue
        if key[2] in granted:
            covered += 1
            continue
        granted.add(key[2])
        shell_cards += 1
    assert covered == 6                                          # 与真跑审计的 6 条一致
    assert shell_cards == 32                                     # ⇒ 36 张卡（＋4 张写卡）
