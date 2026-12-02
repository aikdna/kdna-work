"""930 第 02 线：具名有界工作授权合同（``coworker/bounded_work.py``）。

两段：

1. **决策层**（无执行、无模型）：合同的字段校验、作用域＝本次执行尝试、越界/撤权/换任务/
   重启的反控、外发红线、解释器与删除不进自动格。这里刻意用猴子补丁的假执行器，只测判定。
2. **真实 OS 边界**：用产品自己的 ``ProjectExecutor``（macOS profile）跑真实命令，证明
   "范围内可读可写、范围外/只读根写不进去、外部哨兵不变" —— 不用 mock policy 冒称 OS 拦截。
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from coworker.bounded_work import (
    BoundedWorkAuthority,
    WorkContractError,
    build_contract,
    close_bounded_work,
    configure_bounded_work,
)
from coworker.permissions import Mode, PermissionEngine
from coworker.tools.registry import ToolRegistry


class _FakeExecutor:
    """只回答 check()/close()；判定不依赖它（真实边界由第二段与既有 project 测试覆盖）。"""

    def __init__(self, workspace, *, writable_roots, validator, container=None):
        self.workspace = workspace
        self.validator = validator
        self.closed = False

    def check(self):
        self.validator()

    def close(self):
        self.closed = True

    def interrupt_now(self):
        pass


def _engine(tmp_path):
    root = tmp_path / "work"
    (root / "src").mkdir(parents=True)
    (root / "out").mkdir()
    (root / "src" / "a.txt").write_text("synthetic\n")
    permissions = PermissionEngine(root)
    engine = SimpleNamespace(
        permissions=permissions, registry=ToolRegistry(), approvals=None, audit_context={}
    )
    return engine, root


def _contract(root, *, classes=("read", "compute", "write", "check", "small_edit"), **kw):
    return build_contract(
        project_id="p-1", member_id="m-1", root=root, action_classes=classes,
        issued_by="user", task_id="t-1", **kw,
    )


def _install(engine, root, *, classes=("read", "compute", "write", "check", "small_edit"), **kw):
    contract = _contract(root, classes=classes, **kw)
    configure_bounded_work(engine, contract, executor_factory=_FakeExecutor)
    return contract


# ── 字段与失败面 ────────────────────────────────────────────────────────────

def test_contract_requires_project_member_and_named_work(tmp_path):
    root = tmp_path / "w"; root.mkdir()
    with pytest.raises(WorkContractError) as e:
        build_contract(project_id="", member_id="m", root=root, action_classes=["read"], issued_by="u", task_id="t")
    assert e.value.code == "contract_missing_project"
    with pytest.raises(WorkContractError) as e:
        build_contract(project_id="p", member_id="", root=root, action_classes=["read"], issued_by="u", task_id="t")
    assert e.value.code == "contract_missing_member"
    # taskless（既无 task_id 也无 attempt_id）⇒ 不受理：不得拿永久 SID 顶替权限任务。
    with pytest.raises(WorkContractError) as e:
        build_contract(project_id="p", member_id="m", root=root, action_classes=["read"], issued_by="u")
    assert e.value.code == "contract_needs_named_work"
    # 显式 attempt 也接受。
    ok = build_contract(project_id="p", member_id="m", root=root, action_classes=["read"],
                        issued_by="u", attempt_id="a-1")
    assert ok.named_work == "a-1"


def test_contract_rejects_unknown_classes_and_bad_roots(tmp_path):
    root = tmp_path / "w"; root.mkdir()
    other = tmp_path / "outside"; other.mkdir()
    (root / "src").mkdir()
    with pytest.raises(WorkContractError) as e:
        _contract(root, classes=[])
    assert e.value.code == "contract_no_action_classes"
    with pytest.raises(WorkContractError) as e:
        _contract(root, classes=["read", "sudo"])
    assert e.value.code == "contract_unknown_action_class"
    with pytest.raises(WorkContractError) as e:
        _contract(root, writable_roots=[other])
    assert e.value.code == "contract_writable_outside_root"
    with pytest.raises(WorkContractError) as e:
        _contract(root, writable_roots=[root / "src"], read_only_roots=[root / "src"])
    assert e.value.code == "contract_readonly_invalid"
    with pytest.raises(WorkContractError) as e:
        _contract(root / "missing")
    assert e.value.code == "contract_root_invalid"


# ── 安装后的判定 ────────────────────────────────────────────────────────────

def test_old_source_control_asks_without_the_contract(tmp_path):
    """旧源可达反例：**同一条件**下没装合同时，同一条命令照旧要人批（不是 ImportError）。"""
    engine, root = _engine(tmp_path)
    assert engine.permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).needs_user
    assert engine.permissions.evaluate("write_file", {"path": "out/r.txt", "content": "x"}).needs_user


def test_in_scope_work_runs_without_a_card_and_out_of_scope_does_not(tmp_path):
    engine, root = _engine(tmp_path)
    _install(engine, root)
    permissions = engine.permissions
    # 只读命令（读/算/检查共用同一只读闸门）
    assert permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).allowed
    assert permissions.evaluate("run_shell", {"command": "wc -l src/a.txt"}).allowed
    # 可写根内创建与文件写
    assert permissions.evaluate("write_file", {"path": "out/r.txt", "content": "x"}).allowed
    assert permissions.evaluate("replace_in_file",
                                {"path": "out/r.txt", "old": "x", "new": "y"}).allowed
    assert permissions.evaluate("run_shell", {"command": "mkdir out/deep"}).allowed
    # 越界写 / 只读根写 / 补丁 / 删除：回到原审批或直接拒绝
    assert not permissions.evaluate("write_file", {"path": "../escape.txt", "content": "x"}).allowed
    assert permissions.evaluate("apply_patch", {"patch": "*** Update File: out/r.txt\n"}).needs_user
    assert permissions.evaluate("run_shell", {"command": "rm out/r.txt"}).needs_user
    assert permissions.evaluate("run_shell", {"command": "mv out/r.txt out/s.txt"}).needs_user
    assert permissions.evaluate("run_shell", {"command": "sleep 1", "run_in_background": True}).needs_user


def test_read_only_root_and_symlink_escape_ask(tmp_path):
    engine, root = _engine(tmp_path)
    engine.permissions.task_scope = "attempt-1"
    contract = _contract(root, writable_roots=[root / "out"], read_only_roots=[root / "src"])
    configure_bounded_work(engine, contract, executor_factory=_FakeExecutor)
    permissions = engine.permissions
    assert permissions.evaluate("write_file", {"path": "out/r.txt", "content": "x"}).allowed
    assert not permissions.evaluate("write_file", {"path": "src/a.txt", "content": "x"}).allowed
    # symlink 逃逸：out/escape -> ../.. (工作根之外)
    (root / "out" / "escape").symlink_to(tmp_path, target_is_directory=True)
    assert not permissions.evaluate("write_file",
                                    {"path": "out/escape/leak.txt", "content": "x"}).allowed


def test_shell_cannot_reach_outside_roots_without_a_card(tmp_path):
    """补 b：`cwd` 未变，用相对路径/`..`/变量/花括号/通配跳出去 ⇒ 一定回审批。"""
    engine, root = _engine(tmp_path)
    outside = tmp_path / "outside"; outside.mkdir()
    (outside / "secret.txt").write_text("outside\n")
    _install(engine, root)
    permissions = engine.permissions
    for command in (
        "cat ../outside/secret.txt",
        "cat src/../../outside/secret.txt",
        f"cat {outside / 'secret.txt'}",
        "cat $HOME/secret.txt",
        "cat src/{a,b}.txt",
        "cat src/*.txt",
        "ls ..",
        "cd ..; cat secret.txt",
    ):
        assert permissions.evaluate("run_shell", {"command": command}).needs_user, command
    # 正控：同一路径形状在范围内仍放行
    assert permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).allowed


def test_executable_substitution_and_interpreters_ask(tmp_path):
    engine, root = _engine(tmp_path)
    _install(engine, root)
    permissions = engine.permissions
    for command in (
        "python3 -c \"open('out/x','w')\"",
        "bash -lc 'echo hi'",
        "./src/a.txt",
        "src/cat src/a.txt",
        "sed -i 's/a/b/' src/a.txt",
        "find out -delete",
    ):
        assert permissions.evaluate("run_shell", {"command": command}).needs_user, command


def test_egress_stays_per_call_even_inside_the_work(tmp_path):
    engine, root = _engine(tmp_path)
    _install(engine, root)
    permissions = engine.permissions
    assert permissions.evaluate("run_shell", {"command": "curl https://example.com/x"}).needs_user
    assert permissions.evaluate("run_shell", {"command": "git push origin main"}).needs_user
    # 合同自己永不授予外发（工具类外发与命令行出网都返回 None）。
    authority = engine._bounded_work_install.authority
    resolver = authority.resolver(permissions)
    assert resolver("web_fetch", {"url": "https://example.com"}, None) is None
    assert resolver("run_shell", {"command": "curl https://example.com/x"}, None) is None
    # `web_fetch` 的出席会话判定与装合同前**逐字相同**（合同不改变外发语义）。
    baseline = PermissionEngine(root).evaluate("web_fetch", {"url": "https://example.com"})
    assert permissions.evaluate("web_fetch", {"url": "https://example.com"}) == baseline
    # 渠道外发（external）仍逐条。
    external = SimpleNamespace(category="connector", requires_approval=True)
    assert permissions.evaluate("send_message", {"target": "other"}, external).needs_user


def test_scope_is_the_attempt_and_never_survives_it(tmp_path):
    engine, root = _engine(tmp_path)
    engine.permissions.task_scope = "attempt-1"
    _install(engine, root)
    assert engine.permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).allowed
    # 新执行尝试（run/retry/resume 每次开始都会重建 task_scope）⇒ 不继承
    engine.permissions.begin_task_scope()
    assert engine.permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).needs_user
    # 尝试收口 ⇒ 失效
    engine.permissions.end_task_scope()
    assert engine.permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).needs_user


def test_stale_attempt_binding_is_inert(tmp_path):
    engine, root = _engine(tmp_path)
    engine.permissions.task_scope = "attempt-9"
    contract = _contract(root)
    authority = BoundedWorkAuthority(contract=contract, attempt_id="attempt-8")
    engine.permissions.work_contract_resolver = authority.resolver(engine.permissions)
    assert engine.permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).needs_user


def test_revoked_or_expired_contract_never_comes_back(tmp_path):
    """补 a：已撤销/已过期后的**下一次执行**不复活（含"跨进程重启"＝全新引擎不带合同）。"""
    engine, root = _engine(tmp_path)
    engine.permissions.task_scope = "attempt-1"
    contract = _contract(root, ttl_seconds=None)
    configure_bounded_work(engine, contract, executor_factory=_FakeExecutor)
    authority = engine._bounded_work_install.authority
    assert engine.permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).allowed
    authority.revoke("user_revoked")
    assert engine.permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).needs_user

    # 过期：同一个合同，时钟推到 expires 之后 ⇒ 立刻失效
    engine2, root2 = _engine(tmp_path / "two")
    engine2.permissions.task_scope = "attempt-1"
    frozen = [1000.0]
    contract2 = build_contract(project_id="p", member_id="m", root=root2, action_classes=["read"],
                               issued_by="u", task_id="t", issued_at=frozen[0], ttl_seconds=60)
    configure_bounded_work(engine2, contract2, clock=lambda: frozen[0], executor_factory=_FakeExecutor)
    assert engine2.permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).allowed
    frozen[0] += 61
    assert engine2.permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).needs_user

    # 跨进程重启：全新引擎（新进程的类比）不带合同 ⇒ 同一命令照旧要人批。
    engine3, root3 = _engine(tmp_path / "three")
    assert engine3.permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).needs_user


def test_close_restores_the_previous_executor_and_clears_the_hook(tmp_path):
    engine, root = _engine(tmp_path)
    sentinel_executor = object()
    engine.executor = sentinel_executor
    installed = _install(engine, root)
    assert engine.executor is not sentinel_executor
    assert engine.permissions.work_contract_resolver is not None
    assert close_bounded_work(engine) is True
    assert engine.executor is sentinel_executor
    assert engine.permissions.work_contract_resolver is None
    assert engine.permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).needs_user
    assert close_bounded_work(engine) is False


def test_install_leaves_once_allow_and_mode_untouched(tmp_path):
    engine, root = _engine(tmp_path)
    permissions = engine.permissions
    permissions.mode = Mode.INTERACTIVE
    permissions.session_allow_tools.add("read_file")
    permissions.allow_command_for_session("pwd")
    before_tools = set(permissions.session_allow_tools)
    before_commands = set(permissions.session_allow_commands)
    _install(engine, root)
    assert permissions.mode is Mode.INTERACTIVE
    assert permissions.session_allow_tools == before_tools
    assert permissions.session_allow_commands == before_commands
    assert permissions.work_contract_resolver is not None


def test_action_class_gating_tightens_inside_the_contract(tmp_path):
    engine, root = _engine(tmp_path)
    _install(engine, root, classes=["read"])
    permissions = engine.permissions
    assert permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).allowed
    assert permissions.evaluate("write_file", {"path": "out/r.txt", "content": "x"}).needs_user
    assert permissions.evaluate("replace_in_file",
                                {"path": "out/r.txt", "old": "x", "new": "y"}).needs_user


# ── 真实 OS 边界（macOS profile；没有沙箱的后端跳过并写明）────────────────────

_SANDBOX = Path("/usr/bin/sandbox-exec")


@pytest.mark.skipif(not _SANDBOX.is_file(), reason="no macOS sandbox-exec on this host")
def test_real_os_boundary_holds_for_the_contract_roots(tmp_path):
    """真实解释器/子进程：范围内可读写，范围外与只读根写不进去，外部哨兵不变。"""
    from coworker.bounded_work import configure_bounded_work  # noqa: F401  (import sanity)
    from coworker.tools.project_executor import ProjectExecutor

    root = tmp_path / "work"
    (root / "src").mkdir(parents=True)
    (root / "out").mkdir()
    (root / "src" / "a.txt").write_text("synthetic-input\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("untouched\n")

    executor = ProjectExecutor(
        root, writable_roots=[root / "out"], validator=lambda: None
    )
    try:
        assert executor.run("cat src/a.txt")["exit_code"] == 0
        assert executor.run("printf 'made\\n' > out/r.txt")["exit_code"] == 0
        assert (root / "out" / "r.txt").read_text() == "made\n"
        # 只读根：在 workspace 之内，但不在可写集合里 ⇒ 内核拒绝
        assert executor.run("printf 'x\\n' > src/a.txt")["exit_code"] != 0
        assert (root / "src" / "a.txt").read_text() == "synthetic-input\n"
        # 工作根之外：读与写都拒绝
        assert executor.run(f"cat {sentinel}")["exit_code"] != 0
        assert executor.run(f"printf 'x\\n' > {outside / 'leak.txt'}")["exit_code"] != 0
        assert sentinel.read_text() == "untouched\n"
        assert not (outside / "leak.txt").exists()
    finally:
        executor.close()
