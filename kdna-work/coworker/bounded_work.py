"""具名有界工作授权合同（Named Bounded Work Authorization Contract）。

用户明确批准**一次具名工作**之后，范围内「读 → 算 → 写 → 检查 → 小改」不再逐条出卡；
越界、撤回、工作结束、换成员/项目/任务一律真实失效。

它**不是**一个新权限模式，也不是把"一次允许"升格：

* **批准对象**是具名工作本身 —— ``project_id`` ＋ ``member_id`` ＋ 真实 ``task_id`` 或
  ``attempt_id``；缺一个不受理（``contract_needs_named_work`` 等稳定 code）。
  持续交流（taskless）**必须**先显式声明"哪项工作、何时结束"，不得用永久 SID 或 delivery
  turn 顶替权限任务。
* **作用域＝本次执行尝试**：合同绑定安装那一刻的 ``permissions.task_scope``；``run``／
  ``retry``／``resume`` 每次开始都会重建它（``begin_task_scope``），正常完成、异常、取消、
  停止、生成器关闭都会 ``end_task_scope`` ⇒ 合同**自然失效**，不需要另设计时器。软 TTL 只是
  兜底，绝不替代用户显式撤销。
* **它只能把"问人"变成"放行"** —— 与 ``project_authority``／``directory_authority``／
  ``tier_authority`` 同形状。硬底线、受保护路径、只读模式、无人值守外发都在漏斗更外层，
  这一格够不着；**外发（egress/external/命令带出网意图）永远逐条**，判定在 `_decide`
  里比本层更早，本层再显式挡一次。
* **落地在真实的 OS 边界上**：合同用 ``ProjectExecutor``（macOS profile 或容器）限定只读/可写
  根，网络缺省关闭；隔离后端不可用 ⇒ ``IsolationUnavailable``，**绝不静默降级为无隔离自动运行**。

**如实写明的边界（合同的承诺不得大于它的实际强制力）**：

* 可写根内的**解释器/脚本执行不进自动格**（``scoped_shell.command_scope`` 只认已知只读程序），
  因此"逐条审批"只覆盖**显式命令**；脚本内部仍然可以在可写根内删除文件，由 **OS 边界兜住范围**，
  本层不用表面 ``delete`` 检测去承诺覆盖脚本内删除（删 ``delete_targets`` 命中只是让它回审批）。
* ``read``／``compute``／``check`` 今天共用**同一只读命令闸门**（见 ``READONLY_SHELL_CLASSES``）；
  三个名字是意图标注，不是三道不同的强制力。文件读工具本来就不出卡（漏斗更早放行），合同不改变它。
"""
from __future__ import annotations

import time
import threading
import inspect
import os
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .permissions import Decision, PermissionEngine, is_outbound_call
from .recovery import delete_targets, write_targets
from .risk import RiskClass, classify
from .tools.project_executor import ProjectExecutor, _under
from .tools.shell import shell_tools

#: 合同里的动作类别白名单（路线图 §7「读→算→写→检查→小改」）。
WORK_ACTION_CLASSES: tuple[str, ...] = ("read", "compute", "write", "check", "small_edit")

#: 只读命令闸门（``scoped_shell.command_scope(allow_creators=False)``）今天由这三个类别共用。
READONLY_SHELL_CLASSES: frozenset[str] = frozenset({"read", "compute", "check"})

#: 文件写工具 → 类别。**打补丁/删除类不在这里**（可能删内容 ⇒ 照旧逐条）。
_FILE_ACTION_CLASS: dict[str, str] = {
    "write_file": "write",
    "replace_in_file": "small_edit",
}

#: 合同**永不**覆盖的写工具（可能删内容，或语义不由本层解析）。
_NEVER_AUTO_WRITE_TOOLS: frozenset[str] = frozenset(
    {"apply_patch", "apply_unified_diff", "delete_file", "remove_file"}
)

#: 软 TTL 兜底（秒）。**不替代用户显式撤销**；同一尝试内工作一般远短于此。
DEFAULT_SOFT_TTL_SECONDS = 1800.0


class WorkContractError(ValueError):
    """合同不受理。``code`` 是稳定标识，供测试与上报。"""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class WorkContract:
    """一份具名有界工作的授权合同。字段与失败面见 :func:`build_contract`。"""

    project_id: str
    member_id: str
    root: str
    read_only_roots: tuple[str, ...]
    writable_roots: tuple[str, ...]
    action_classes: frozenset[str]
    issued_by: str
    issued_at: float
    expires_at: Optional[float] = None
    task_id: str = ""
    attempt_id: str = ""

    @property
    def named_work(self) -> str:
        """这份合同批准的**是哪项工作**（审计用；不用于判定）。"""
        return self.task_id or self.attempt_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "member_id": self.member_id,
            "task_id": self.task_id,
            "attempt_id": self.attempt_id,
            "root": self.root,
            "read_only_roots": list(self.read_only_roots),
            "writable_roots": list(self.writable_roots),
            "action_classes": sorted(self.action_classes),
            "issued_by": self.issued_by,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
        }


def _canonical_dir(raw: Any) -> Path:
    try:
        path = Path(str(raw)).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise WorkContractError("contract_root_invalid", f"not a resolvable directory: {raw!r}")
    if not path.is_dir() or path == Path("/"):
        raise WorkContractError("contract_root_invalid", f"not a usable work root: {path}")
    return path


def build_contract(
    *,
    project_id: str,
    member_id: str,
    root: Any,
    action_classes: Iterable[str],
    issued_by: str,
    issued_at: Optional[float] = None,
    ttl_seconds: Optional[float] = DEFAULT_SOFT_TTL_SECONDS,
    task_id: str = "",
    attempt_id: str = "",
    read_only_roots: Iterable[Any] = (),
    writable_roots: Optional[Iterable[Any]] = None,
) -> WorkContract:
    """校验并冻结一份合同。任何一条不满足都抛 :class:`WorkContractError`（稳定 code）。

    * 缺 ``project_id``／``member_id`` ⇒ 拒（``contract_missing_project`` / ``contract_missing_member``）；
    * 既没有真实 ``task_id`` 也没有 ``attempt_id`` ⇒ 拒（``contract_needs_named_work``）——
      这就是"taskless 持续交流不得用永久 SID 或 delivery turn 顶替权限任务"的那一格；
    * 类别集合为空或含未知类别 ⇒ 拒（``contract_no_action_classes`` / ``contract_unknown_action_class``）；
    * 根必须真实存在；可写根非空且**都在工作根之内**；只读根也在工作根之内，且与可写根不重叠、
      不相互包含 ⇒ 否则 ``contract_root_invalid`` / ``contract_writable_outside_root`` /
      ``contract_readonly_invalid``。
    """
    project = str(project_id or "").strip()
    member = str(member_id or "").strip()
    task = str(task_id or "").strip()
    attempt = str(attempt_id or "").strip()
    issuer = str(issued_by or "").strip()
    if not project:
        raise WorkContractError("contract_missing_project", "project_id is required")
    if not member:
        raise WorkContractError("contract_missing_member", "member_id is required")
    if not task and not attempt:
        raise WorkContractError(
            "contract_needs_named_work",
            "a real task_id or attempt_id is required; a permanent session id is not a work scope",
        )

    classes = frozenset(str(name).strip() for name in action_classes if str(name).strip())
    if not classes:
        raise WorkContractError("contract_no_action_classes", "at least one action class is required")
    unknown = classes - set(WORK_ACTION_CLASSES)
    if unknown:
        raise WorkContractError(
            "contract_unknown_action_class", f"unknown action class(es): {sorted(unknown)}"
        )

    work_root = _canonical_dir(root)
    writable = [_canonical_dir(p) for p in (writable_roots if writable_roots is not None else [work_root])]
    readonly = [_canonical_dir(p) for p in (read_only_roots or ())]
    if not writable:
        raise WorkContractError("contract_root_invalid", "no writable root")
    if any(not _under(p, work_root) for p in writable):
        raise WorkContractError(
            "contract_writable_outside_root", "every writable root must be inside the work root"
        )
    if any(not _under(p, work_root) for p in readonly):
        raise WorkContractError(
            "contract_readonly_invalid", "every read-only root must be inside the work root"
        )
    if any(_under(r, w) or _under(w, r) for r in readonly for w in writable):
        raise WorkContractError(
            "contract_readonly_invalid", "a read-only root must not overlap a writable root"
        )

    issued = float(issued_at if issued_at is not None else time.time())
    expires = None if ttl_seconds is None else issued + float(ttl_seconds)
    return WorkContract(
        project_id=project,
        member_id=member,
        root=str(work_root),
        read_only_roots=tuple(str(p) for p in readonly),
        writable_roots=tuple(str(p) for p in writable),
        action_classes=classes,
        issued_by=issuer or "user",
        issued_at=issued,
        expires_at=expires,
        task_id=task,
        attempt_id=attempt,
    )


@dataclass
class BoundedWorkAuthority:
    """一份已安装合同的活对象：作用域检查、撤销、解析器。"""

    contract: WorkContract
    attempt_id: str
    revoked: bool = False
    revoked_reason: str = ""
    _clock: Callable[[], float] = field(default=time.time, repr=False, compare=False)
    _lifecycle_lock: Any = field(default_factory=threading.RLock, repr=False, compare=False)

    @property
    def writable_roots(self) -> list[Path]:
        return [Path(p) for p in self.contract.writable_roots]

    @property
    def read_only_roots(self) -> list[Path]:
        return [Path(p) for p in self.contract.read_only_roots]

    @property
    def all_roots(self) -> list[Path]:
        return [*self.writable_roots, *self.read_only_roots]

    def revoke(self, reason: str = "user_revoked") -> None:
        """撤回：**先失效**，再让调用方停当前执行、丢弃旧审批。撤回不复活（重启也不）。"""
        with self._lifecycle_lock:
            self.revoked = True
            self.revoked_reason = str(reason or "revoked")

    def expired(self) -> bool:
        expires = self.contract.expires_at
        return expires is not None and self._clock() >= expires

    def active(self, permissions: Optional[PermissionEngine]) -> bool:
        """这份合同现在还算数吗？（未撤销、未过期、且仍在本执行尝试内）"""
        if self.revoked or self.expired():
            return False
        if permissions is None:
            return False
        scope = str(getattr(permissions, "task_scope", "") or "")
        return bool(scope) and scope == self.attempt_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract": self.contract.to_dict(),
            "attempt_id": self.attempt_id,
            "revoked": self.revoked,
            "revoked_reason": self.revoked_reason,
            "active": not (self.revoked or self.expired()),
        }

    # -- 判定 ---------------------------------------------------------------
    def resolver(
        self, permissions: PermissionEngine
    ) -> Callable[[str, dict[str, Any], Any], Optional[Decision]]:
        """宿主装进 ``PermissionEngine.work_contract_resolver`` 的那一格。

        **只可能把 ask 变 allow**：不认识的动作、越界的路径、外发、解释器、后台命令
        一律返回 ``None``（回到原逐条审批）。
        """

        def resolve(
            tool_name: str, arguments: dict[str, Any], metadata: Any = None
        ) -> Optional[Decision]:
            if not self.active(permissions):
                return None
            arguments = arguments or {}
            # 红线：外发永远逐条（工具类与命令行带出网意图）。更早的漏斗层已经挡过，
            # 这里再挡一次，免得顺序变化把它让进来。
            if is_outbound_call(tool_name, arguments, metadata):
                return None
            if classify(tool_name, metadata) in {RiskClass.EGRESS, RiskClass.EXTERNAL}:
                return None
            if tool_name == "run_shell":
                return self._shell_decision(permissions, arguments)
            cls = _FILE_ACTION_CLASS.get(tool_name)
            if cls is None or cls not in self.contract.action_classes:
                return None
            if not self._file_targets_inside(tool_name, arguments):
                return None
            return Decision(
                True,
                f"在已批准的有界工作范围内（{cls}）",
                rule=f"bounded-work:{cls}",
                rung="bounded-work",
            )

        return resolve

    def _file_targets_inside(self, tool_name: str, arguments: dict[str, Any]) -> bool:
        """文件写工具的目标必须全在可写根内，且不在只读根内。解析不出目标 ⇒ 不放行。"""
        targets = write_targets(tool_name, arguments)
        if not targets:
            return False
        writable = self.writable_roots
        readonly = self.read_only_roots
        for raw in targets:
            path = (Path(self.contract.root) / raw).resolve()
            if not any(_under(path, w) for w in writable):
                return False
            if any(_under(path, r) for r in readonly):
                return False
        return True

    def _shell_decision(
        self, permissions: PermissionEngine, arguments: dict[str, Any]
    ) -> Optional[Decision]:
        """``run_shell`` 的判定。读/算/检查一把只读闸门；创建类只认可写根。"""
        if arguments.get("run_in_background"):
            return None
        command = str(arguments.get("command", "") or "")
        if not command.strip():
            return None
        # 删除是单独的一次决定，即使它在可写根内、即使脚本能绕过本层。
        if delete_targets(command) is not None:
            return None
        try:
            cwd, env = permissions.scoped_shell_context()
        except Exception:  # noqa: BLE001 — 拿不到真实执行器范围 ⇒ 不放行
            return None

        from .scoped_shell import command_scope

        roots = self.all_roots
        if self.contract.action_classes & READONLY_SHELL_CLASSES:
            scope = command_scope(command, roots=roots, cwd=cwd, env=env, allow_creators=False)
            if scope is not None and self._paths_inside(scope.paths, roots):
                return Decision(
                    True,
                    "在已批准的有界工作范围内（只读命令）",
                    rule="bounded-work:read",
                    rung="bounded-work",
                )
        if "write" in self.contract.action_classes:
            writable = self.writable_roots
            scope = command_scope(command, roots=writable, cwd=cwd, env=env, allow_creators=True)
            if scope is not None and self._paths_inside(scope.paths, writable):
                return Decision(
                    True,
                    "在已批准的有界工作范围内（可写根内创建）",
                    rule="bounded-work:write",
                    rung="bounded-work",
                )
        return None

    def _paths_inside(self, paths: Iterable[str], roots: list[Path]) -> bool:
        return all(any(_under(Path(p), root) for root in roots) for p in paths)


_RECOVERY_DIRECTORY_ENTRY_LIMIT = 2048


class _BoundedRecovery:
    """The original recovery hook, with the isolated executor's write boundary."""

    def __init__(self, store: Any, authority: BoundedWorkAuthority, permissions: Any, executor: Any):
        self._store = store
        self._authority = authority
        self._permissions = permissions
        self._executor = executor

    @property
    def enabled(self) -> bool:
        # Readiness keeps the session hook's existing semantics. In particular,
        # retirement must not turn this off and fall through to an ordinary rm.
        return bool(getattr(self._store, "enabled", False))

    def trash(self, path: str | Path, *, reason: str = "") -> Any:
        from .protected_paths import is_protected_name, protected_dirs, protected_reason
        from .recovery import RecoveryError

        authority = self._authority
        # Revoke cannot return while an already admitted host-side move is in
        # flight. Every target in a multi-path rm has to acquire this gate again.
        with authority._lifecycle_lock:
            if not authority.active(self._permissions):
                _raise_revoked()
            self._executor.check()
            target = Path(path).expanduser().resolve(strict=True)
            writable, readonly = authority.writable_roots, authority.read_only_roots
            if (not any(_under(target, root) for root in writable)
                    or any(_under(target, root) or _under(root, target) for root in readonly)):
                raise RecoveryError("bounded recovery target is outside the writable roots")
            roots = [Path(authority.contract.root), *authority.all_roots]
            protected = protected_dirs(roots)
            if (protected_reason(target, roots=roots, protected=protected)
                    or any(_under(directory, target) for directory in protected)):
                raise RecoveryError("bounded recovery target contains a protected path")
            # Moving a directory also moves its read-only descendants. Do not let
            # the host trash path bypass the profile's recursive protected names.
            # A bounded scan fails closed instead of silently dropping coverage.
            pending = [target] if target.is_dir() else []
            seen = 0
            while pending:
                with os.scandir(pending.pop()) as entries:
                    for entry in entries:
                        seen += 1
                        if seen > _RECOVERY_DIRECTORY_ENTRY_LIMIT:
                            raise RecoveryError("bounded recovery directory cannot be verified within the limit")
                        if is_protected_name(entry.name):
                            raise RecoveryError("bounded recovery directory contains a protected path")
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
            # Re-check after directory inspection rather than spending its whole
            # duration on a stale scope/root/path observation.
            if not authority.active(self._permissions):
                _raise_revoked()
            self._executor.check()
            if target.resolve(strict=True) != target:
                raise RecoveryError("bounded recovery target path changed")
            # Use the same store/session view and its own recovery-root guard;
            # nothing here creates a store, widens its roots, or restores bytes.
            return self._store.trash(target, reason=reason)


def _shell_recovery_hook(engine: Any, registry: Any) -> Any:
    """Retain the actual old shell hook, including a deliberate None/disabled hook."""
    original = registry.get("run_shell") if registry is not None else None
    if original is not None:
        try:
            captured = inspect.getclosurevars(inspect.unwrap(original.func)).nonlocals
        except (TypeError, ValueError):
            captured = {}
        if "recovery" in captured:
            return captured["recovery"]
    return getattr(engine, "recovery", None)


@dataclass
class _PendingActionTransition:
    """Host-owned, one-use bridge for the exact approval parked during installation."""

    prompt_id: str
    tool_call_id: str
    tool_name: str
    arguments: dict[str, Any]
    attempt_id: str
    previous_executor: Any
    previous_cwd: str
    previous_env: dict[str, str]
    executor: Any
    cwd: str
    env: dict[str, str]
    consumed: bool = False
    _lock: Any = field(default_factory=threading.Lock, repr=False, compare=False)


@dataclass
class _BoundedWorkInstall:
    """一次安装的现场，供 :func:`close_bounded_work` 精确还原。"""

    authority: BoundedWorkAuthority
    executor: Any
    previous_executor: Any
    previous_roots: Any
    previous_envelope: Any
    previous_interrupt_hooks: Any
    previous_resolver: Any
    registry: Any
    shell_tools: list[tuple[Any, Any]]
    resolver: Any
    pending_transition: Optional[_PendingActionTransition] = None


def configure_bounded_work(
    engine: Any,
    contract: WorkContract,
    *,
    approved_by: str = "user",
    clock: Callable[[], float] = time.time,
    executor_factory: Callable[..., Any] = ProjectExecutor,
) -> dict[str, Any]:
    """把一份合同装到 live engine 上（作用域＝安装那一刻的执行尝试）。

    * 复用 ``ProjectExecutor`` 作为**真实 OS 边界**（只读/可写根、网络缺省关闭）；
      隔离后端不可用 ⇒ :class:`~coworker.tools.executor_policy.IsolationUnavailable`
      **向上抛**（fail closed），绝不退回无隔离自动运行。
    * **不改** ``mode``，**不清** ``session_allow_tools``／``session_allow_commands``
      ——「一次允许」的语义保持原样；合同是新开的一个具名条目。
    """
    permissions = engine.permissions
    if getattr(engine, "_bounded_work_install", None) is not None:
        raise WorkContractError("bounded_work_already_installed", "close the current work contract first")
    attempt_id = str(getattr(permissions, "task_scope", "") or "")
    if not attempt_id:
        raise WorkContractError(
            "contract_no_active_attempt", "install a work contract inside an execution attempt"
        )
    authority = BoundedWorkAuthority(contract=contract, attempt_id=attempt_id, _clock=clock)

    root = Path(contract.root)
    writable = authority.writable_roots
    readonly = authority.read_only_roots
    executor = executor_factory(
        root, writable_roots=writable, validator=lambda: authority.active(permissions) or _raise_revoked()
    )

    previous_executor = getattr(engine, "executor", None)
    previous_roots = getattr(permissions, "roots", None)
    previous_envelope = getattr(permissions, "engine_envelope", None)
    previous_hooks = getattr(engine, "_interrupt_hooks", None)
    previous_resolver = getattr(permissions, "work_contract_resolver", None)
    bounded_roots = (
        [{"path": str(p), "writable": True} for p in writable]
        + [{"path": str(p), "writable": False} for p in readonly]
    )
    # Prepare every replacement before changing the live engine. Keep the original
    # callable for close: it also owns recovery, approval/path guards, and the
    # original executor's background task table. Rebuilding it would lose that state.
    # Fresh ToolSpec identities prevent stale directory/approval references reviving.
    registry = getattr(engine, "registry", None)
    bound_tools = []
    try:
        original_recovery = _shell_recovery_hook(engine, registry)
        recovery = (_BoundedRecovery(original_recovery, authority, permissions, executor)
                    if original_recovery is not None else None)
        if registry is not None:
            for fn in shell_tools(
                executor,
                approvals=getattr(engine, "approvals", None),
                recovery=recovery,
                roots=bounded_roots,
                session_id=str(getattr(engine, "audit_context", {}).get("session_id") or "") or None,
            ):
                old = registry.get(fn.__name__)
                if old is not None:
                    bound_tools.append((old, replace(old, func=fn)))
            if any(registry.get(old.name) is not old for old, _new in bound_tools):
                raise ValueError("Bound tool registration changed")
    except Exception:
        executor.close()
        raise

    engine.executor = executor
    engine._interrupt_hooks = [executor.interrupt_now]
    permissions.roots = bounded_roots

    # 只读根／越界写的工具层闸门（与 project_authority 同形状）：**只能拒**。
    def envelope(name: str, arguments: dict[str, Any], metadata: Any):
        # 合同不再有效（越界/撤权/换尝试/过期）⇒ 本格**不表态**，交回原漏斗逐条问人。
        # 刻意不在这里 `executor.check()`：那时它会抛，而 `engine_envelope` 的任何拒绝都被
        # `evaluate` 当成**终局**（`needs_user=False`），与"撤权后回原审批"不符。
        if not authority.active(permissions):
            return None
        # 仍在合同内：真实执行器的完整性检查照跑（根被替换 / cwd 逃逸 ⇒ 抛，fail closed）。
        executor.check()
        prior = previous_envelope(name, arguments, metadata) if previous_envelope else None
        if prior is not None and getattr(prior, "allowed", None) is False:
            return prior
        if name in _NEVER_AUTO_WRITE_TOOLS or name in _FILE_ACTION_CLASS:
            targets = write_targets(name, arguments or {})
            if not targets:
                return prior
            for raw in targets:
                path = (root / raw).resolve()
                if (not any(_under(path, p) for p in writable)
                        or any(_under(path, p) for p in readonly)):
                    return Decision(False, "bounded-work: write target outside the writable roots")
        return prior

    permissions.engine_envelope = envelope
    resolver = authority.resolver(permissions)
    permissions.work_contract_resolver = resolver

    # 只重绑引擎既有的三个 shell 工具；schemas/metadata/validator 保持宿主原契约。
    if registry is not None:
        registry._tools = {**registry._tools, **{new.name: new for _old, new in bound_tools}}

    engine._bounded_work_install = _BoundedWorkInstall(
        authority=authority,
        executor=executor,
        previous_executor=previous_executor,
        previous_roots=previous_roots,
        previous_envelope=previous_envelope,
        previous_interrupt_hooks=previous_hooks,
        previous_resolver=previous_resolver,
        registry=registry,
        shell_tools=bound_tools,
        resolver=resolver,
    )
    engine.bounded_work = {**authority.to_dict(), "approved_by": str(approved_by or "user")}
    return engine.bounded_work


def mark_bounded_work_pending_action(
    engine: Any,
    *,
    prompt_id: str,
    tool_call_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    previous_executor: Any,
    previous_cwd: str,
    previous_env: dict[str, str],
) -> bool:
    """Record the host's explicit grant for a live parked approval, after configure.

    The host must take the prompt/call and old execution context before installation,
    from its actual pending approval (never client-selected fields). Nothing here
    resolves a prompt or mints an approval. The marker cannot be replaced/rearmed.
    """
    from .permissions import relevant_env

    install = getattr(engine, "_bounded_work_install", None)
    if (install is None or install.pending_transition is not None
            or not install.authority.active(engine.permissions)
            or not prompt_id or not tool_call_id or tool_name != "run_shell"
            or not isinstance(arguments, dict)
            or install.previous_executor is not previous_executor
            or engine.executor is not install.executor):
        return False
    install.pending_transition = _PendingActionTransition(
        prompt_id=str(prompt_id), tool_call_id=str(tool_call_id), tool_name=tool_name,
        arguments=deepcopy(arguments), attempt_id=install.authority.attempt_id,
        previous_executor=previous_executor, previous_cwd=str(previous_cwd),
        previous_env=relevant_env(previous_env), executor=install.executor,
        cwd=str(install.executor.binding_cwd()), env=relevant_env(install.executor.environment()),
    )
    return True


def transition_bounded_work_pending_snapshot(
    engine: Any, tool_call: Any, snapshot: Any, *, approved_by: str
) -> Any:
    """Allow only a host-recorded isolated-environment change for one pending call.

    Call immediately before ActionApprovalStore.approve. Ordinary approvals keep
    their original snapshot. The exact action and executable still have to match
    their pre-prompt identity; the execution boundary will verify the new snapshot
    again. A contract does not rebind scripts, outbound calls or out-of-scope work.
    """
    from .permissions import ActionBindingError, ActionSnapshot, _binding_mismatch, relevant_env

    install = getattr(engine, "_bounded_work_install", None)
    marker = install.pending_transition if install is not None else None
    if (marker is None
            or str(getattr(tool_call, "id", "")) != marker.tool_call_id
            or getattr(tool_call, "name", None) != marker.tool_name):
        return snapshot
    # Even a failed or no-longer-in-scope transition cannot be tried again later.
    with marker._lock:
        if marker.consumed:
            return snapshot
        marker.consumed = True
    arguments = getattr(tool_call, "arguments", None)
    if arguments != marker.arguments:
        raise ActionBindingError("command_changed", "the pending call arguments changed after review")
    if (approved_by != "user" or not install.authority.active(engine.permissions)
            or str(engine.permissions.task_scope) != marker.attempt_id
            or engine.executor is not marker.executor
            or engine.permissions.work_contract_resolver is not install.resolver):
        return snapshot
    # Re-hash the executable in the ORIGINAL context: simply reviewing again in
    # the new environment would silently approve code changed while the user read.
    command = str(arguments.get("command", ""))
    original_now = ActionSnapshot.capture(
        marker.tool_name, command, cwd=marker.previous_cwd, env=marker.previous_env,
    )
    reason, detail = _binding_mismatch(snapshot, original_now)
    if reason:
        raise ActionBindingError(reason, detail)
    old = marker.previous_executor
    if (str(old.binding_cwd()) != marker.previous_cwd
            or relevant_env(old.environment()) != marker.previous_env):
        raise ActionBindingError("action_changed", "the original pending execution context changed")
    executor = marker.executor
    if (str(executor.binding_cwd()) != marker.cwd
            or relevant_env(executor.environment()) != marker.env):
        raise ActionBindingError("action_changed", "the installed execution context changed")
    spec = engine.registry.get(marker.tool_name)
    metadata = spec.metadata if spec is not None else None
    bounded = install.resolver(marker.tool_name, arguments, metadata)
    decision = engine.permissions.evaluate(marker.tool_name, arguments, metadata)
    if (bounded is None or not bounded.allowed or not decision.allowed
            or bounded.rung != "bounded-work" or decision.rung != "bounded-work"):
        return snapshot
    current = ActionSnapshot.capture(marker.tool_name, command, cwd=marker.cwd, env=marker.env)
    if snapshot.cwd != current.cwd:
        raise ActionBindingError("cwd_changed", "the pending action's working directory changed")
    if snapshot.command != current.command or snapshot.argv != current.argv:
        raise ActionBindingError("command_changed", "the pending action changed")
    if snapshot.exe_path != current.exe_path or snapshot.exe_sha256 != current.exe_sha256:
        raise ActionBindingError("executable_changed", "the isolated context resolved a different executable")
    return current


def _raise_revoked() -> None:
    from .tools.executor_policy import IsolationUnavailable

    raise IsolationUnavailable("bounded_work_authority_revoked")


def close_bounded_work(engine: Any, *, reason: str = "attempt_closed") -> bool:
    """收口一份已安装合同：**先失效**，再停用执行器、还原现场。返回是否真的收口过。"""
    install = getattr(engine, "_bounded_work_install", None)
    if install is None:
        return False
    authority = install.authority
    authority.revoke(reason)
    # Stop the isolated process group before returning a usable original shell.
    # References to these discarded closures remain bound to this closed executor;
    # neither a new attempt nor a new contract can reactivate the old authority.
    try:
        install.executor.close()
    except Exception:  # noqa: BLE001 — 收口不能因关闭执行器失败而中断
        pass
    registry = install.registry
    if registry is not None:
        restored = {
            old.name: replace(old)
            for old, bounded in install.shell_tools
            if registry.get(old.name) is bounded
        }
        # A host that replaced a tool in the meantime owns the newer registration.
        registry._tools = {**registry._tools, **restored}
    permissions = engine.permissions
    permissions.work_contract_resolver = install.previous_resolver
    permissions.engine_envelope = install.previous_envelope
    permissions.roots = install.previous_roots
    if getattr(engine, "executor", None) is install.executor:
        engine.executor = install.previous_executor
    engine._interrupt_hooks = install.previous_interrupt_hooks
    engine._bounded_work_install = None
    if hasattr(engine, "bounded_work"):
        engine.bounded_work = None
    return True
