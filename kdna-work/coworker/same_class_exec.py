"""Same-class command diagnostics and workspace/attempt-scoped authorization.

`coverage_detail`/`shell_coverage_key` describe syntax only; their three-part
keys MUST NOT authorize execution. `scoped_coverage_key` additionally checks
literal operand semantics, actual cwd, canonical workspace and task scope.
The default remains off. Existing exact-command session grants are separate.
Unknown commands/options/expansion and out-of-scope paths always ask again.
This permission classifier is not an OS sandbox or a complete shell interpreter.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from .risk import SHELL_TOOL, RiskClass, hard_floor_rule, shell_egress_reason

#: 「删除」类程序（W21：「删除…仍逐条」）。
DELETE_PROGRAMS: frozenset[str] = frozenset(
    {"rm", "rmdir", "unlink", "shred", "srm", "trash", "gio"}
)

#: 「改文件系统／项目结构」类程序（W21：「改项目结构仍逐条」）。
STRUCTURE_PROGRAMS: frozenset[str] = frozenset(
    {
        "cp", "mv", "install", "mkdir", "touch", "ln", "chmod", "chown", "chgrp",
        "truncate", "tee", "dd", "patch", "rsync", "tar", "zip", "unzip", "gzip",
        "gunzip", "bzip2", "xz", "git-lfs",
    }
)

#: 「解密与凭据」类程序（W21 红线：「解密与凭据 fail closed」）。
CREDENTIAL_PROGRAMS: frozenset[str] = frozenset(
    {
        "pass", "gpg", "gpg2", "openssl", "security", "age", "sops", "secret-tool",
        "keyctl", "ssh-keygen", "ssh-add", "security-tool",
    }
)

#: 能变成任意命令的外壳／解释器／包装器 —— **形状判不出来，一律逐条**。
INTERPRETER_PROGRAMS: frozenset[str] = frozenset(
    {
        "sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish", "python", "python2",
        "python3", "perl", "ruby", "node", "deno", "bun", "php", "lua", "awk", "gawk",
        "xargs", "eval", "source", "env", "sudo", "doas", "nohup", "setsid", "nice",
        "ionice", "time", "command", "exec", "find", "make", "cmake", "npx",
    }
)

#: **改环境／换目录**的 shell 内建（第 222 件）：**只允许**出现在**开头那一条 `cd <dir>`** 里
#: （它被单独剥掉、dir 进审计）；出现在链的**别处**一律逐条 —— 它会改变后面各段看到的环境，
#: 只判"各段形状"就判不准了（⛔ fail closed）。
ENV_PROGRAMS: frozenset[str] = frozenset(
    {"cd", "pushd", "popd", "export", "unset", "set", "source", ".", "umask", "ulimit",
     "alias", "unalias"}
)

#: **shell 关键字**（第 222 件补）：`for`／`do`／`done`／`if`… 是**语法**、不是程序 —— 用"程序名"
#: 去判它们等于**没判**。**⛔ 一律逐条**。⚠️ 这一条是**真实那一趟抓出来的**：分段判定上线后，
#: `for …; do …; done` 会被切成 `for …`／`do …`／`done` 三段，而 `for`／`do` 当时不在任何排除表里
#: ⇒ 一个循环体里包着 `rm -rf` 的循环**会跟只读循环同形**（第一次授权之后不再出卡）⇒ **删除被覆盖**。
#: ⇒ 关键字**整类逐条**，洞当场堵上。
SHELL_KEYWORDS: frozenset[str] = frozenset(
    {"if", "then", "elif", "else", "fi", "for", "while", "until", "do", "done", "case",
     "esac", "in", "select", "function", "return", "break", "continue", "!"}
)

#: "子命令位置是删除动作"的 token（保守：命中就逐条）。
DELETE_TOKENS: frozenset[str] = frozenset(
    {"rm", "rmdir", "unlink", "delete", "remove", "clean", "prune", "shred", "trash",
     "erase", "wipe", "drop"}
)

#: 就地写的开关 —— 同一程序带这些开关的形态**自成一类之外**（直接逐条，不进覆盖）。
INLINE_WRITE_FLAGS: frozenset[str] = frozenset(
    {"-i", "--in-place", "-o", "--output", "--delete", "-delete", "--remove",
     "--force-with-lease"}
)

#: "多子命令程序"：形状里**要带第一个位置参数**（子命令位置），才能把 `git status` 与 `git rm` 分成两类。
SUBCOMMAND_PROGRAMS: frozenset[str] = frozenset(
    {
        "git", "hg", "svn", "npm", "pnpm", "yarn", "pip", "pip3", "uv", "poetry",
        "docker", "podman", "kubectl", "gh", "cargo", "go", "brew", "apt", "apt-get",
        "systemctl", "az", "gcloud", "aws", "terraform", "ansible",
    }
)

#: 为什么这条命令**不进"同类覆盖"**——机器可读的稳定原因（只进审计，⛔ 不是上屏句子）。
SAME_CLASS_EXCLUDED = "same-class exec: this command is never covered (see same_class_exec.exclusion_reason)"

#: **判不出来**（含管道／重定向／单独的 `&`／反引号／`$(`／`(`／`||`）——**整条逐条**的稳定原因。
NOT_JUDGEABLE = "not_judgeable(operators)"

#: `Decision.reason`：沿用既有 allow 理由的英文风格（只进审计／工具卡徽标，⛔ 不是新文案）。
SAME_CLASS_REASON = "same-class exec auto-allowed by this task's one authorization"

#: `Decision.rule`：§25 不变式要的"这次引用了哪一条规则"（带形状，机器可读）。
SAME_CLASS_RULE = "same-class exec: {shape}"


def _basename(token: str) -> str:
    return posixpath.basename(token) or token


def _split(command: str) -> tuple[str, ...]:
    """Best-effort argv（与 `permissions.parse_argv` 同一处实现，这里只为了少一层导入环）。"""
    from .permissions import parse_argv

    return tuple(parse_argv(command))


@dataclass(frozen=True)
class Coverage:
    """一条执行命令的**同类判读结果**（第 222 件起：`cd` 前缀已剥、`&&`／`;` 已分段）。"""

    key: tuple[str, str, str]         # **（工具, 风险类, 形状）**——覆盖的键
    shape: str                        # 形状：`段1形状 && 段2形状 …`
    cwd: str                          # 被剥掉的 `cd <dir>`（只改工作目录；**进审计**）
    segments: tuple[str, ...]         # 判过的真实命令段（逐条可核）


def _scan_segments(command: str) -> tuple[Optional[list[str]], str]:
    """按**顶层** `&&`／`;` 切段 ⇒ `(段, "")`；碰到别的操作符 ⇒ `(None, 稳定原因)`。

    **⛔ 这不是"更宽松的操作符门"**：它只认 `&&`／`;` 这两种"顺序执行"；其余会让语义变的东西
    （`|`、`>`、`<`、`&`、`` ` ``、`$(`、`(`、`||`）**照旧一律逐条**，只是**原因分开报**
    （下一件的靶子要按原因排优先级）。
    """
    segments: list[str] = []
    buf: list[str] = []
    quote = ""
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(command[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "\\":
            buf.append(ch)
            if i + 1 < n:
                buf.append(command[i + 1])
            i += 2
            continue
        if ch == "&":
            if command[i + 1:i + 2] == "&":          # `&&` ⇒ 段分隔
                segments.append("".join(buf))
                buf = []
                i += 2
                continue
            return None, "background_amp"            # 单独的 `&`（后台）⇒ 逐条
        if ch == ";":
            segments.append("".join(buf))
            buf = []
            i += 1
            continue
        if ch == "|":
            return None, "pipe"                      # `|`／`||` ⇒ 逐条（会改语义）
        if ch in (">", "<"):
            return None, "redirect"                  # 重定向 ⇒ 逐条
        if ch == "`":
            return None, "substitution"
        if ch == "(":
            return None, "grouping"
        if ch in ("{", "}"):
            return None, "grouping"                  # `{ …; }` 分组 ⇒ 逐条
        if ch == "$" and command[i + 1:i + 2] == "(":
            return None, "substitution"
        buf.append(ch)
        i += 1
    if quote:
        return None, "unclosed_quote"                # 引号不闭合 ⇒ 判不出
    segments.append("".join(buf))
    return [seg.strip() for seg in segments if seg.strip()], ""


def _strip_cd_prefix(segments: list[str]) -> tuple[list[str], str]:
    """剥掉开头的 `cd <dir>`（**只改工作目录**）——返回 `(剩下的段, cwd)`。

    严格：只认**一条 `cd` ＋ 一个路径参数**（允许 `-P`／`-L`／`-` 这类开关）的行；
    认不出 ⇒ 原样返回（那段照旧过排除表 ⇒ 大概率逐条，**fail closed**）。
    """
    cwd = ""
    rest = list(segments)
    while rest:
        argv = _split(rest[0])
        if len(argv) < 2 or _basename(argv[0]) != "cd":
            break
        args = list(argv[1:])
        while args and args[0] in ("-P", "-L", "--"):
            args = args[1:]
        if len(args) != 1:
            break
        cwd = args[0]
        rest = rest[1:]
    return rest, cwd


def _segment_exclusion_reason(command: str) -> str:
    """**单段**（不含任何操作符）为什么不能进"同类覆盖"；能进则返回空串。"""
    from .permissions import proposed_command
    from .recovery import delete_targets

    text = proposed_command(SHELL_TOOL, {"command": command}) or ""
    if not text:
        return NOT_JUDGEABLE
    # ① 红线①：外发永远逐条（与 permissions 那一格共用一处实现）。
    if shell_egress_reason(text) is not None:
        return "outbound"
    # ⑥ 灾难性命令：更外层本来就终局拒绝，这里再挡一道。
    if hard_floor_rule(text) is not None:
        return "hard_floor"
    argv = _split(text)
    if not argv:
        return NOT_JUDGEABLE
    program = _basename(argv[0])
    if not program:
        return NOT_JUDGEABLE
    # ⑤ 外壳／解释器／包装器 ⇒ 能变成任意命令。
    if program in INTERPRETER_PROGRAMS:
        return "interpreter"
    # ⑤' 改环境／换目录的内建（`cd` 只许出现在开头那一条、且已被剥掉）⇒ 链里再见到就逐条。
    if program in ENV_PROGRAMS:
        return "env_prefix"
    # ⑤'' **shell 关键字**（`for`／`do`／`done`…）：语法不是程序 ⇒ 判不了 ⇒ 逐条。
    if program in SHELL_KEYWORDS:
        return "shell_keyword"
    # ② 删除类程序。
    if program in DELETE_PROGRAMS:
        return "delete"
    # ③ 改文件系统／项目结构。
    if program in STRUCTURE_PROGRAMS:
        return "structure"
    # ④ 解密与凭据（程序名一层）。
    if program in CREDENTIAL_PROGRAMS:
        return "credential"
    rest = list(argv[1:])
    # ② "子命令位置是删除动作"（`git rm` 之类；保守，宁可多问一次）。
    if any(_basename(token) in DELETE_TOKENS for token in rest):
        return "delete"
    # ③ 就地写的开关（`sed -i`／`sort -o` …）⇒ 直接逐条。
    if any(token in INLINE_WRITE_FLAGS for token in rest):
        return "in_place_write"
    # ④ 凭据样子的名字出现在命令行里 ⇒ fail closed。
    from .permissions import is_credential_like

    if is_credential_like(text):
        return "credential_like"
    # 删除的形状（`rm`／`unlink`／`find -delete` 那一族，与恢复档共用判据）。
    if delete_targets(text) is not None:
        return "delete"
    return ""


def coverage_detail(command: str) -> Optional[Coverage]:
    """这条执行命令的**同类判读**（`cd` 已剥、`&&`／`;` 已分段）；判不出／不该覆盖 ⇒ `None`。

    **逐条纪律**：**任一段**碰到排除表里的任何一条 ⇒ **整条**不进覆盖（⛔ 不做"部分覆盖"）；
    **含管道／重定向／`&`／`||`… 的整条** ⇒ 也 `None`（见 :func:`_scan_segments`）。
    """
    from .permissions import proposed_command

    text = proposed_command(SHELL_TOOL, {"command": command}) or ""
    if not text:
        return None
    # 整条先过两道"整条级"判据（它们自己会扫链／扫子命令，与 permissions 同源）。
    if shell_egress_reason(text) is not None or hard_floor_rule(text) is not None:
        return None
    segments, operator_reason = _scan_segments(text)
    if not segments:
        return None
    real, cwd = _strip_cd_prefix(segments)
    if not real:
        return None
    shapes: list[str] = []
    for segment in real:
        if _segment_exclusion_reason(segment):
            return None
        argv = _split(segment)
        program = _basename(argv[0])
        rest = list(argv[1:])
        flags = tuple(sorted(t for t in rest if t.startswith("-") and t != "--"))
        positional = [t for t in rest if not t.startswith("-")]
        subcommand = positional[0] if (program in SUBCOMMAND_PROGRAMS and positional) else "-"
        shapes.append(f"{program}|{subcommand}|{' '.join(flags) or '-'}|{len(positional)}")
    shape = " && ".join(shapes)
    return Coverage(
        key=(SHELL_TOOL, RiskClass.EXEC.value, shape),
        shape=shape,
        cwd=cwd,
        segments=tuple(real),
    )


def exclusion_reason(command: str) -> str:
    """这条命令**为什么不能进"同类覆盖"**；能进则返回空串（机器可读的稳定原因）。

    ⛔ 一律 **fail closed**：判不准（含 shell 操作符、认不出程序名）⇒ 返回一个原因 ⇒ 照旧逐条。
    """
    from .permissions import proposed_command

    text = proposed_command(SHELL_TOOL, {"command": command}) or ""
    if not text:
        return NOT_JUDGEABLE
    if shell_egress_reason(text) is not None:
        return "outbound"
    if hard_floor_rule(text) is not None:
        return "hard_floor"
    segments, operator_reason = _scan_segments(text)
    if not segments:
        return operator_reason or NOT_JUDGEABLE
    real, _cwd = _strip_cd_prefix(segments)
    if not real:
        return NOT_JUDGEABLE
    for index, segment in enumerate(real):
        reason = _segment_exclusion_reason(segment)
        if reason:
            return reason if len(real) == 1 else f"segment[{index}]: {reason}"
    return ""


def command_shape(command: str) -> Optional[str]:
    """执行类命令的**"同类"形状**：`程序 ｜ 子命令 ｜ 选项签名 ｜ 位置参数个数`；判不出 ⇒ `None`。

    * **不认整条命令行**：同一条命令**换个参数值**仍是同一个形状（这才是"同类"）；
    * **选项签名进形状**：`sed -n …` 与 `sed -i …`／`git status -s` 与 `git commit --amend`
      ⇒ **不同类**（读形态与写形态不会被混成一类）；
    * **多子命令程序**（`git`／`npm`／`docker` …）**把子命令位置也带进形状**
      （`git status` 与 `git rm` 分成两类）；
    * **`cd <dir> && …` 的 `cd` 前缀不进形状**（它只改工作目录）；`&&`／`;` 链的形状＝**各段形状用
      ` && ` 接起来**（⇒ 链长与各段形态都进同一个键）。
    """
    detail = coverage_detail(command)
    return detail.shape if detail is not None else None


def shell_coverage_key(command: str) -> Optional[tuple[str, str, str]]:
    """这条执行命令的**"同类覆盖"键**＝`（工具, 风险类, 形状）`；不进覆盖 ⇒ `None`。

    只认 `run_shell`（唯一带命令行的执行类工具）—— ⛔ 别的执行类工具没有形状可判 ⇒ 逐条。
    """
    detail = coverage_detail(command)
    return detail.key if detail is not None else None


def exec_coverage_key(
    tool_name: str,
    arguments: dict[str, Any],
    metadata: Any = None,
    overrides: Any = None,
) -> Optional[tuple[str, str, str]]:
    """（工具, 风险类, 形状）—— 这个动作能不能进"同类覆盖"，不能 ⇒ `None`。

    读不经过卡；写走 `permission_tiers` 那一档；**外发／删除／改结构／解密与凭据**一律 `None`
    （见 :func:`exclusion_reason`）；**别名认不出的执行类工具也不进**（没有命令行形状可判）。
    """
    if tool_name != SHELL_TOOL:
        return None
    from .permissions import proposed_command

    command = proposed_command(tool_name, arguments or {})
    if not command:
        return None
    return shell_coverage_key(command)


def granted_shapes(keys: Sequence[tuple[str, str, str]]) -> list[str]:
    """只读视图：这批键里的形状（给面板／测试读"这一档今天替谁省了问"）。"""
    return sorted({key[2] for key in keys})


def scoped_coverage_key(command: str, *, workspace, task_scope: str, cwd, env=None) -> Optional[tuple[str, ...]]:
    """Authorization key; a syntax-only shape is never a scope capability."""
    from pathlib import Path
    from .scoped_shell import command_scope

    detail = coverage_detail(command)
    if detail is None or not task_scope:
        return None
    root = Path(workspace)
    scope = command_scope(command, roots=[root], cwd=cwd, env=env,
                          require_cwd_inside=True)
    if scope is None:
        return None
    return (*detail.key, str(root), task_scope, *scope.executables)
