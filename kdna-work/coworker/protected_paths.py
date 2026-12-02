"""受保护路径 —— 可写根内的 `.git` / `.agents` / `.codex` / `.project-artifacts` 递归只读
（阶段 17i；`.project-artifacts` 见 930 交付完整性）。

**这三类目录为什么是"只读面"，而不是"要批准的动作"**：它们都不是工作产物，而是**下一次
运行时的行为**：

* `.git/hooks/pre-commit` 会在**人**下一次 `git commit` 时执行；
* `.git/config` 的 `alias.*` 会在**人**下一次敲 `git <alias>` 时执行；
* `.agents/skills` / `.codex/…` 是人**和 agent 自己的指令面**（技能、设置）——写它们等于
  让一次动作把权限留到未来。

**`.project-artifacts`（930 交付完整性，实测来源）**：这是产品自己写**不可覆盖产物**的地方——
`…/deliveries/<turn>/<hash>/<name>` 是**已登记快照**（登记摘要一经写下，字节就不该再变），
`…/<task_id>-v<N>.md` 是**每任务每版一份**的工作副本。2026-09-30 的真实交付旅程里，模型前一轮
用 `write_file` 交付并产生了登记与快照，**下一轮又用 `write_file` 原地覆盖了同一个快照**：
登记摘要没变（`df899cab…`）、盘上变成 `3e6bf46f…`，于是负责人从项目成果入口**打不开旧版**
（`delivery_snapshot_changed`），产品自己的 `verify_chain()` 也判第 1 条不符。触发路径完全自然
（模型 `cd` 进去备份旧稿，随后就把那里的文件当成"要改的文件"）。所以它和 `.git` 同一档：**终局
拒绝**，没有模式、白名单、常设规则或批准能打开它。合法路径不变——在工作目录里写新版本、再交付，
产品生成**新**快照。

所以这一层是**终局拒绝**（`allowed=False, needs_user=False`），和硬底线同一个语义档：没有
模式、白名单、会话授权、常设规则或事后批准能把它打开。人如果真的需要改自己的 git 元数据，
在他自己的终端里改——那正是"授权"应该发生的地方。

## 判据怎么算（三条，顺序执行）

1. **名字**：候选路径（`.resolve()` 之后）落在某个可写根内时，路径分量里只要有
   `.git` / `.agents` / `.codex` / `.project-artifacts` 就拒绝。**递归**由这条覆盖——分量
   检查不分深度（`.project-artifacts` 的**任何**深度都在内：`deliveries/…` 与任务副本一样）。
2. **`gitdir:` 指针**：`.git` 是**文件**而不是目录时（linked worktree / submodule /
   `--separate-git-dir`），真正要保护的是它指向的那个目录。指针目标被解析出来当作受保护目录，
   **不管它叫什么名字**（否则 `.git` → `.gitdirs/main` 是一条现成的绕行口子）。相对指针按
   指针文件所在目录解析。
3. **符号链接**：候选路径先 `.resolve()`，所以"链接指进受保护目录"与"链接里的路径"都按
   **真实目标**判；受保护目录本身也按解析后的真实路径登记（`.git` 是**指向别处的符号链接**时，
   `resolve()` 会把 `.git` 这个分量吃掉，名字判据就不够了）。

## 两处**比字面更严**的地方（有意，代价写明）

* **大小写**：`.GIT` / `.Git` 也判受保护。原因是**实测**：本机 APFS 大小写不敏感，
  `os.path.exists(root/".GIT/config")` 对 `root/".git/config"` 返回 True——只逐字比对名字就是
  一条真口子（见 `tests/test_protected_paths.py::test_case_variant_of_a_protected_dir_is_refused`）。
  代价：在**大小写敏感**的文件系统上，一个名叫 `.Git` 的无关目录也会被拒。
* **`gitdir:` 判据对三个名字都生效**（不止 `.git`）。代价：`.agents` / `.codex` 恰好是
  `gitdir:` 文本时会被当成指针解析。两者都是 fail-closed 方向。

## 不做 Unicode 兼容折叠（有实测依据，不是省事）

本机实测 `.ｇｉｔ`（全角）**解析到另一个不存在的路径**（`exists: False`，`NFKC` 才会塌成
`.git`）——也就是说 macOS 上全角不是绕行口子，而做 NFKC 折叠会把无关名字（如 `ﬁle`）也拖进
受保护判定。四个受保护名都是纯 ASCII，规范等价（NFC/NFD）对它没有影响（实测 NFD 名字解析
后逐字不变）。所以这里只折叠**大小写**。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

# 四个受保护名。改名会改变契约（测试与证据文档逐条引用它们）。
# 前三个是"下一次运行时的行为"（阶段 17i）；`.project-artifacts` 是产品自己的**不可覆盖产物
# 存储**（930 交付完整性：已登记快照 + 每任务每版工作副本）。四者同档：写它们都不是"工作产物"，
# 而是覆盖产品已经登记好、或用户唯一一份的字节。
PROTECTED_DIR_NAMES: tuple[str, ...] = (".git", ".agents", ".codex", ".project-artifacts")

_FOLDED_NAMES = frozenset(name.casefold() for name in PROTECTED_DIR_NAMES)

# `gitdir:` 指针文件的读取上限：真实指针只有几十字节，上限只是拒绝解析一个被塞满的巨文件。
_MAX_POINTER_BYTES = 4096
_GITDIR_PREFIX = "gitdir:"

# shell 面里"操作数就是写目标"的命令。**这是尽力而为的第二道线**，不是任意代码的边界——
# `run_shell` 本质上是任意代码执行，真正的边界是执行器沙箱（17j/17k）。这里列出的是
# `SHELL_PROTECTED_COVERAGE` 里逐条点名的形状，未列形状**不声称**被覆盖。
_ALL_OPERANDS_MUTATORS = frozenset(
    {
        "rm",
        "rmdir",
        "touch",
        "mkdir",
        "truncate",
        "chmod",
        "chown",
        "shred",
        "tee",
    }
)
# 只有**最后一个**操作数才是写目标（前面的是源）。
_LAST_OPERAND_MUTATORS = frozenset({"cp", "mv", "ln", "install"})
# 写目标由 `of=` 参数命名。
_OF_PARAM_MUTATORS = frozenset({"dd"})
# 只有带 `-i`（原地改写）时才写。
_IN_PLACE_MUTATORS = frozenset({"sed", "perl"})
_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)*)?")

# 覆盖面自述：进证据文档与审计，别让"覆盖了多少"只存在于注释里。
SHELL_PROTECTED_COVERAGE: dict[str, Any] = {
    "covered": [
        "四个受保护名 `.git` / `.agents` / `.codex` / `.project-artifacts`（最后一个是 930 "
        "交付完整性加的：已登记快照与任务工作副本对**工具**只读）",
        "文件写工具四个（write_file / replace_in_file / apply_patch / apply_unified_diff）的全部目标",
        "shell 重定向 `>` / `>>`（含 `sh -c '…'` / `bash -lc '…'` 里的载荷）",
        "shell 里操作数即写目标的命令：rm / rmdir / touch / mkdir / truncate / chmod / chown / shred / tee",
        "shell 里最后一个操作数是写目标的命令：cp / mv / ln / install",
        "`dd of=<path>`",
        "`sed -i` / `perl -i`（带 -i 才判）",
        "Python 文件脚本以 `--output <path>` 或 `--output=<path>` 点名的字面目标",
        "`cd <字面目录>` 之后的相对目标（逐段推进的虚拟 cwd）",
    ],
    "not_covered": [
        "`git config`（本地作用域会写 `.git/config`，而 alias 又能在人下次敲 `git x` 时执行）："
        "它不点名路径，拦住它又会挡掉「配好一个新仓库」这种常态操作。**这是本单具名登记的"
        "已知缺口**，交给 17k 授权阶梯决定怎么收紧",
        "不点名路径却会写文件的一切形态：`python -c` / `node -e` / `tar -x` / `unzip` / "
        "`git apply` / 编辑器会话 / `make` 目标 / 构建脚本——`run_shell` 是任意代码执行，"
        "本层只是第二道线，不是边界",
        "命令替换算出来的目标（`> \"$(git rev-parse --git-dir)/config\"`）：本层不展开 "
        "`$(…)` / 反引号，也不做变量展开（只认字面路径与字面 `cd`）",
        "MCP / connector 工具自己的写路径（不走 `PermissionEngine` 的四类写工具，也不经 shell）",
        "执行器被**直接**调用（不经 `shell_tools.run_shell` 包装）时的路径检查",
        "Windows 上的路径语义（本机与 runner 都是 macOS；`\\` 分隔、盘符、8.3 短名未验）",
    ],
    "note": (
        "本层只收紧、不放宽：它把一些动作从'要批准'变成'终局拒绝'，从不把拒绝变成放行。"
    ),
}


# --------------------------------------------------------------------------- #
# 路径解析
# --------------------------------------------------------------------------- #


def _resolve(path: Any) -> Optional[Path]:
    """`Path.resolve()`，把符号链接、`..`、`~` 都解开；解不开时给 None（不抛给调用方）。"""
    try:
        return Path(path).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def root_paths(roots: Iterable[Any]) -> list[Path]:
    """把 `PermissionEngine` 的 roots 形状（dict / str / RootDir-like）归一成解析后的 Path。"""
    out: list[Path] = []
    for root in roots or []:
        if isinstance(root, dict):
            raw = root.get("path")
        elif isinstance(root, (str, Path)):
            raw = root
        else:  # duck-typed RootDir-like
            raw = getattr(root, "path", None)
        resolved = _resolve(raw) if raw is not None else None
        if resolved is not None and resolved not in out:
            out.append(resolved)
    return out


def is_protected_name(part: str) -> bool:
    """单个路径分量是否是受保护名（大小写不敏感，理由见模块 docstring）。"""
    return part.casefold() in _FOLDED_NAMES


def _exists_or_is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.exists()
    except OSError:
        return False


def _gitdir_target(entry: Path) -> Optional[Path]:
    """`gitdir:` 指针文件指向的目录（相对指针按指针文件所在目录解析），或 None。"""
    try:
        if not entry.is_file() or entry.stat().st_size > _MAX_POINTER_BYTES:
            return None
        text = entry.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        line = line.strip()
        if line.casefold().startswith(_GITDIR_PREFIX):
            raw = line[len(_GITDIR_PREFIX) :].strip().strip('"').strip("'")
            if not raw:
                return None
            target = Path(raw).expanduser()
            if not target.is_absolute():
                target = entry.parent / target
            return _resolve(target)
    return None


def protected_dirs(roots: Iterable[Any]) -> list[Path]:
    """可写根内**解析后**的受保护目录（含符号链接目标与 `gitdir:` 指针目标）。"""
    found: list[Path] = []
    for base in root_paths(roots):
        for name in PROTECTED_DIR_NAMES:
            entry = base / name
            if not _exists_or_is_link(entry):
                continue
            real = _resolve(entry)
            if real is None:
                continue
            if real.is_dir():
                if real not in found:
                    found.append(real)
                continue
            target = _gitdir_target(real)
            if target is not None and target not in found:
                found.append(target)
    return found


# --------------------------------------------------------------------------- #
# 判定
# --------------------------------------------------------------------------- #


def _under(candidate: Path, base: Path) -> bool:
    """`candidate` 是否在 `base` 之内（含相等）；分量逐段比，大小写不敏感（见 docstring）。"""
    c, b = candidate.parts, base.parts
    if len(c) < len(b):
        return False
    return all(x == y or x.casefold() == y.casefold() for x, y in zip(c, b))


def protected_reason(
    candidate: Path | str,
    *,
    roots: Iterable[Any],
    protected: Optional[Sequence[Path]] = None,
) -> Optional[str]:
    """候选路径是否命中受保护面；命中就给一条**稳定可审计**的理由，否则 None。

    只对**可写根之内**的目标作答：根外的写由既有的"路径不在可写目录"那一层拒绝，本层不抢它的
    话（否则审计里会出现两个理由，归因变糊）。
    """
    target = _resolve(candidate)
    if target is None:
        return None
    bases = root_paths(roots)
    for base in bases:
        if not _under(target, base):
            continue
        relative = target.parts[len(base.parts) :]
        for part in relative:
            if is_protected_name(part):
                return (
                    f"protected path: {part} is read-only (recursive) under {base} — "
                    f"{target} cannot be modified by a tool"
                )
    known = list(protected) if protected is not None else protected_dirs(bases)
    for directory in known:
        if _under(target, directory):
            return (
                f"protected path: {target} is inside the read-only directory {directory} "
                f"(reached through a symlink or a gitdir pointer)"
            )
    return None


def _candidate(raw: str, base_dir: Optional[Path]) -> Optional[Path]:
    text = str(raw or "").strip()
    if not text:
        return None
    path = Path(text).expanduser()
    if not path.is_absolute() and base_dir is not None:
        path = base_dir / path
    return _resolve(path)


def protected_write_reason(
    tool_name: str,
    arguments: Optional[dict[str, Any]],
    *,
    roots: Sequence[Any],
    base_dir: Optional[Path] = None,
) -> Optional[str]:
    """四个文件写工具的目标里有没有受保护路径。

    目标提取复用 `recovery.write_targets`（与"改前快照"同一份解析：`write_file` /
    `replace_in_file` 的 `path`，`apply_patch` / `apply_unified_diff` 的补丁正文）。**两个用途
    共用一份解析**是故意的：如果这里自己再写一份，快照覆盖的文件和被保护判定的文件就会漂移。
    """
    from .recovery import write_targets  # 惰性 import：保持本模块在最底层，不引入环

    targets = write_targets(tool_name, arguments or {})
    if not targets:
        return None
    known = protected_dirs(roots)
    for raw in targets:
        reason = protected_reason(
            _candidate(raw, base_dir) or raw, roots=roots, protected=known
        )
        if reason is not None:
            return reason
    return None


# --------------------------------------------------------------------------- #
# shell 面（第二道线）
# --------------------------------------------------------------------------- #


def _redirection_targets(tokens: Sequence[str]) -> list[str]:
    """`>` / `>>` 的目标。shlex 会把 `>x` 粘成一个 token，`> x` 分成两个。"""
    out: list[str] = []
    for index, token in enumerate(tokens):
        if token in {">", ">>"}:
            if index + 1 < len(tokens):
                out.append(tokens[index + 1])
            continue
        if token.startswith(">") and len(token) > 1:
            out.append(token.lstrip(">"))
    return [t for t in out if t and t not in {"/dev/null", "&1", "&2"}]


def _python_script_outputs(tokens: Sequence[str]) -> list[str]:
    """Read literal output options passed to a Python file script."""
    arguments = iter(tokens[1:])
    for token in arguments:
        if token.startswith(("-c", "-m")):
            return []
        if not token.startswith("-"):
            if not token.endswith(".py"):
                return []
            break
    else:
        return []

    outputs = []
    for argument in arguments:
        if argument == "--":
            break
        option, equals, value = argument.partition("=")
        if option != "--output":
            continue
        path = value if equals else next(arguments, "")
        if path and not path.startswith("-") and not any(char in path for char in "$`*?[]<>|;&"):
            outputs.append(path)
    return outputs


def _write_operands(head: str, tokens: Sequence[str]) -> list[str]:
    """该命令的写目标操作数。"""
    operands = [t for t in tokens[1:] if t and not t.startswith("-")]
    if head in _ALL_OPERANDS_MUTATORS:
        return operands
    if head in _LAST_OPERAND_MUTATORS:
        return operands[-1:]
    if head in _OF_PARAM_MUTATORS:
        return [t.split("=", 1)[1] for t in tokens[1:] if t.startswith("of=")]
    if head in _IN_PLACE_MUTATORS:
        writes_in_place = any(t == "-i" or t.startswith("-i") for t in tokens[1:])
        # `sed -i 's/a/b/' file` 的脚本是第一个操作数，不是文件。
        return operands[1:] if writes_in_place else []
    if _PYTHON.fullmatch(head):
        return _python_script_outputs(tokens)
    return []


def _literal_cd(tokens: Sequence[str]) -> Optional[str]:
    """`cd <字面目录>` 的目标（带变量 / 通配符 / 多参数时不猜）。"""
    if len(tokens) == 2 and tokens[0] == "cd" and tokens[1] != "-":
        return tokens[1]
    return None


def shell_write_reason(
    command: str,
    *,
    cwd: str | Path = "",
    roots: Optional[Sequence[Any]] = None,
    _depth: int = 0,
) -> Optional[str]:
    """命令里有没有**点名**受保护路径的写。这是第二道线（`run_shell` 是任意代码执行）。"""
    mentions = shell_write_mentions(command, cwd=cwd, _depth=_depth)
    if not mentions:
        return None
    bases = root_paths(roots) if roots else []
    if not bases:
        resolved_cwd = _resolve(cwd) if cwd else None
        bases = [resolved_cwd] if resolved_cwd is not None else []
    known = protected_dirs(bases)
    for raw, at in mentions:
        reason = protected_reason(
            _candidate(raw, at) or raw, roots=bases, protected=known
        )
        if reason is not None:
            return reason
    return None


def shell_write_mentions(
    command: str,
    *,
    cwd: str | Path = "",
    _depth: int = 0,
) -> list[tuple[str, Optional[Path]]]:
    """命令里**字面点名**的写目标，按 (原样操作数, 当时的基准目录) 逐条列出。

    这是**同一份解析**的两个用途：① 受保护路径判定（上面）；② 930 交付完整性的"本轮 shell
    真的改了哪个文件"观察（`coworker/engine.py`）。两份解析若各写一份，被保护的文件和过账的
    文件就会漂移——所以只有这一个走法。

    只认字面形状（与 `SHELL_PROTECTED_COVERAGE` 同名的那几张表）：命令替换、变量展开、
    `python -c` / `tar -x` 之类"不点名路径却会写文件"的形态**一条都不给**，调用方必须自己
    再核盘上字节是否真的变了（见 `coworker/engine.py::_note_shell_writes`）。
    """
    if _depth > 3 or not command.strip():
        return []

    from .risk import _shell_payload, _split_segments  # 复用同一份 shell 解析

    found: list[tuple[str, Optional[Path]]] = []
    virtual_cwd = _resolve(cwd) if cwd else None
    segments = _split_segments(command)
    # 分段里 `cd x` 只影响**同一语句**之后的部分，但语句边界与分段边界重叠得足够好：
    # 逐段推进虚拟 cwd 是保守近似（多出来的影响只会让判定更严，不会更松）。
    for tokens in segments:
        if not tokens:
            continue
        # `VAR=value cmd …`：跳过前置赋值。
        while tokens and "=" in tokens[0] and not tokens[0].startswith(("=", "-")):
            name, _, _value = tokens[0].partition("=")
            if not name.replace("_", "").isalnum():
                break
            tokens = tokens[1:]
        if not tokens:
            continue

        moved = _literal_cd(tokens)
        if moved is not None:
            virtual_cwd = _resolve(_candidate(moved, virtual_cwd) or moved)
            continue

        for raw in _redirection_targets(tokens):
            found.append((raw, virtual_cwd))

        head = Path(tokens[0]).name
        for raw in _write_operands(head, tokens):
            found.append((raw, virtual_cwd))

        payload, _positionals = _shell_payload(tokens)
        if payload:
            found.extend(
                shell_write_mentions(payload, cwd=virtual_cwd or "", _depth=_depth + 1)
            )
    return found


def shell_write_paths(command: str, *, cwd: str | Path = "") -> list[tuple[str, Path]]:
    """`shell_write_mentions` 解析出的 `(原样操作数, 绝对候选路径)`（按路径去重）。

    **候选**二字是实话：它只说"这条命令字面点名了这个路径"，不说"这个路径真的被改了"。
    调用方（930 交付证据）必须再比执行前后的盘上事实。
    """
    out: list[tuple[str, Path]] = []
    for raw, at in shell_write_mentions(command, cwd=cwd):
        resolved = _candidate(raw, at)
        if resolved is not None and all(path != resolved for _, path in out):
            out.append((raw, resolved))
    return out


def shell_refusal_payload(
    command: str, *, cwd: str = "", roots: Optional[Sequence[Any]] = None
) -> Optional[dict[str, Any]]:
    """`Executor.run` 形状的拒绝载荷，或 None。形状与 `hard_floor_refusal` 对齐。"""
    reason = shell_write_reason(command, cwd=cwd, roots=roots)
    if reason is None:
        return None
    return {
        "command": command,
        "cwd": cwd,
        "exit_code": None,
        "output": "",
        "timed_out": False,
        "truncated": False,
        "refused": True,
        "protected_path": reason,
        "error": (
            f"{reason}. Refused in every mode: this is a read-only surface, not an "
            f"approval prompt — a git hook or an agent config written now would run "
            f"later. Make the change yourself if you really need it."
        ),
    }
