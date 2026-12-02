"""**受限执行档（sandbox-backed auto-run）**——候选 C1 · 第 173 件（2026-09-29）。

**它是什么（一句话）**：**命令真的跑在受限档（OS 沙箱）里**的时候，**一小撮"只读、绝不出网、
绝不越界写"的命令可以免掉那一次逐条审批** —— 因为**边界已经由沙箱兜住**
（`tools/local_sandbox.py`：`deny default`、**默认无网**、可写范围＝权限引擎自己的根）。

**⛔ 它不是什么**（这一档的价值是"**边界兜住 ⇒ 少问**"，**不是**"少问 ⇒ 放松边界"）：

* **默认关**：`config.sandbox_auto_run = False` ⇒ **今天行为逐字不变**（这条命令还是要卡）；
* **名单宁窄不宽**：只有 :data:`AUTO_RUN_PREFIXES` 里那些**只读**程序；**argv 精确前缀**
  （与 `allowed_commands` 同一套匹配口径），**且命令里不许有任何 shell 操作符**
  （`;`／`&&`／`|`／重定向／命令替换）——**一次都不例外**；
* **外发仍永远单独问**（红线①）：`risk.shell_egress_reason` 命中的命令**即使名字在表里也不免**
  （表里本来也不放任何出网程序，这里再挡一道）；
* **不在受限档里 ⇒ 这一档整个不生效**（`sandboxed=False` ⇒ 一律不放行）——**没有沙箱就没有"少问"**；
* **硬底线／受保护路径／无人值守漏斗**都在 `permissions.evaluate()` 的**更外层**，这一档**够不着**。

**为什么表里是这些**（逐条理由在 :data:`AUTO_RUN_PREFIXES` 的值里）——共同点只有一条：
**只读、只写标准输出、不会改这台机器上的任何字节**；凡是有"就地写／执行任意代码／出网"可能的，
**一律不放**（`find` 有 `-exec/-delete`、`sort` 有 `-o`、`sed` 裸的可能是 `-i`、`awk`/`python3`/
`bash` 是任意代码 ⇒ **全部点名叫它们继续走审批**）。
"""

from __future__ import annotations

import re
import shlex
from typing import Optional

#: **档内可免问的前缀 → 为什么它在这一档里**（argv 精确前缀；⛔ 宁窄不宽）。
AUTO_RUN_PREFIXES: dict[str, str] = {
    "ls": "列目录：只读、只写标准输出",
    "pwd": "打印当前目录：只读",
    "cat": "打印文件：只读（重定向会被操作符门挡掉）",
    "head": "取开头若干行：只读",
    "tail": "取末尾若干行：只读",
    "wc": "数行/字/字节：只读",
    "grep": "按模式找行：只读",
    "cut": "按列切：只读、只写标准输出",
    "tr": "字符转换：只读、只写标准输出",
    "uniq": "去重相邻行：只读、只写标准输出",
    "diff": "比较两个文件：只读",
    "cmp": "逐字节比较：只读",
    "od": "十六进制转储：只读",
    "stat": "看文件元数据：只读",
    "file": "判文件类型：只读",
    "shasum": "算摘要：只读",
    "sha256sum": "算摘要：只读",
    "md5sum": "算摘要：只读",
    "cksum": "算校验和：只读",
    "basename": "取文件名：只读",
    "dirname": "取目录名：只读",
    "realpath": "解析路径：只读",
    "sed -n": "**只认 `-n`（打印）形态**：只读；裸 `sed`/`-i` 就地写 **不在表里**",
}

#: **明说"不进表、继续走审批"的那一类**（写进数据里，好让评审一眼看到边界的形状）。
AUTO_RUN_EXCLUDED: dict[str, str] = {
    "find": "`-exec`／`-delete` 能改机器（操作符门挡不住 `+` 形态）",
    "sort": "`-o` 能就地写文件",
    "awk": "是任意代码（`system()` 之类）",
    "sed": "裸的可能是 `-i`（就地写）；只有 `sed -n` 在表里",
    "python3/node/bash/sh/make/pytest": "任意代码执行",
    "mkdir/mv/cp/rm/tee/touch/chmod/ln": "写盘（删除还会另走既有升级）",
    "curl/wget/nc/ssh/git/gh": "出网／远端写（红线①：外发永远单独问）",
}

#: 命令里出现这些 ⇒ 一律不放（与 `permissions._has_shell_operators` 同一用意）。
_OPERATOR_RE = re.compile(r"[;&|<>`]|\$\(")
#: 命令里出现这些 ⇒ 一律不放（belt & braces：URL 形状本身就是外发信号）。
_URL_RE = re.compile(r"://|@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
#: 含通配 ⇒ **路径静态判不了** ⇒ 一律不放（"宁窄不宽"）。
_GLOB_RE = re.compile(r"[*?\[\]{}~]")

#: **第二档（第 174 件）：受限档内的"工作区内写"** —— 逐条判过、**只放这四个**。
#: 前提（缺一不放）：**在受限档里** ＋ **命令无任何 shell 操作符** ＋ **每个非开关参数都解析在
#: 工作区内**（含通配一律不放）。删除类、改权限类、软链类**一律不进表**（理由见下）。
AUTO_RUN_WRITE_PREFIXES: dict[str, str] = {
    "mkdir": "建目录：只影响工作区内路径；越界写在沙箱里被 `Operation not permitted` 拒",
    "cp": "复制：两端都解析在工作区内（源与目标都过同一道路径门）",
    "mv": "移动／改名：同上，**两端都必须在工作区内**",
    "touch": "建空文件／改 mtime：只影响工作区内路径",
}

#: **明说不进第二档**的那一类（逐条判的结果，写进数据里）。
AUTO_RUN_WRITE_EXCLUDED: dict[str, str] = {
    "rm": "**删除不可逆**，而且它今天走的是**另一条升级路径**（回收/批量删除阈值）⇒ 仍要卡",
    "tee": "几乎总是配管道用（管道本来就被操作符门挡掉），单独放它没有实际收益",
    "chmod": "改权限不是产出，而且能把文件变成可执行 ⇒ 改变「这个工作区里有什么」的语义",
    "ln": "**软链能指向工作区外** ⇒ 经典绕过；即使沙箱挡住写入，语义上也不该免问",
    "dd/truncate/split/csplit": "能就地截断/覆写既有文件；语义上按「写」另判 ⇒ 不进本档",
}


#: Strict per-command boolean short-option whitelist for ``AUTO_RUN_WRITE_PREFIXES``.
#: Any long option (e.g. ``--target-directory=/outside``, ``--backup``) or non-whitelisted
#: short option (e.g. ``-t``, ``-t/outside``, ``-S``, ``-b``, ``-s``) fails closed.
_WRITE_SAFE_SHORT_FLAGS: dict[str, frozenset[str]] = {
    "mkdir": frozenset({"p", "v"}),
    "cp": frozenset({"r", "R", "a", "p", "n", "v", "f", "i"}),
    "mv": frozenset({"n", "v", "f", "i"}),
    "touch": frozenset({"a", "c", "m"}),
}


def _token_path_safe_readonly(
    text: str,
    root,
    *,
    is_path_inside_workspace,
    is_sensitive_credential_path,
) -> bool:
    if is_sensitive_credential_path(text) is not None:
        return False
    norm = text.replace("\\", "/")
    parts = norm.split("/")
    has_traversal = ".." in parts
    is_abs_or_home = norm.startswith(("/", "~"))
    if root is None:
        if is_abs_or_home or has_traversal:
            return False
    else:
        if is_abs_or_home or has_traversal or "/" in norm:
            if not is_path_inside_workspace(text, root):
                return False
        else:
            # Bare filename in cwd: if it exists (including a symlink), confirm
            # its resolved target stays strictly inside the workspace root.
            candidate = root / text
            if candidate.exists() or candidate.is_symlink():
                if not is_path_inside_workspace(candidate, root):
                    return False
    return True


def _readonly_paths_safe(argv: list[str], workspace=None) -> bool:
    """Verify read-only shell arguments do not escape workspace or access credentials."""
    from pathlib import Path
    from .workspace_safe import (
        extract_flag_embedded_values,
        is_path_inside_workspace,
        is_sensitive_credential_path,
    )

    root: Optional[Path] = None
    if workspace is not None:
        try:
            root = Path(workspace).expanduser().resolve()
        except OSError:
            return False
    after_double_dash = False
    for token in argv[1:]:
        text = str(token)
        if not after_double_dash and text == "--":
            after_double_dash = True
            continue
        if not after_double_dash and text.startswith("-"):
            for embedded in extract_flag_embedded_values(text):
                if not _token_path_safe_readonly(
                    embedded,
                    root,
                    is_path_inside_workspace=is_path_inside_workspace,
                    is_sensitive_credential_path=is_sensitive_credential_path,
                ):
                    return False
            # Also catch short-flag + bare escaping symlink without dots/slashes (e.g. `grep -fleak a.txt`).
            if root is not None and not text.startswith("--") and len(text) > 2:
                tail = text[2:]
                if tail and "/" not in tail and "\\" not in tail:
                    cand = root / tail
                    if cand.is_symlink() and not is_path_inside_workspace(cand, root):
                        return False
            continue
        if not _token_path_safe_readonly(
            text,
            root,
            is_path_inside_workspace=is_path_inside_workspace,
            is_sensitive_credential_path=is_sensitive_credential_path,
        ):
            return False
    return True


def auto_run_reason(command: str, *, sandboxed: bool, workspace=None) -> Optional[str]:
    """**这一条命令能不能免问**；不能 ⇒ `None`（调用方照旧走审批）。

    ⛔ 只要有一条不满足就 `None`：**不在受限档里**／**空命令**／**带任何 shell 操作符**／
    **带 URL 形状**／**访问凭据或环境变量**／**越出工作区边界**／**argv 不匹配表里任何前缀**。
    """

    if not sandboxed:
        return None                      # **没有沙箱 ⇒ 没有"少问"的资格**
    text = str(command or "").strip()
    if not text or _OPERATOR_RE.search(text) or _URL_RE.search(text):
        return None
    try:
        argv = shlex.split(text)
    except ValueError:
        return None
    if not argv:
        return None
    # **出网意图**：即使名字在表里也不免（红线① 的同一把判据）。
    from .risk import shell_egress_reason
    from .workspace_safe import is_credential_or_env_command

    if shell_egress_reason(text) is not None:
        return None
    if is_credential_or_env_command(text) is not None:
        return None
    if not _readonly_paths_safe(argv, workspace=workspace):
        return None
    for prefix in sorted(AUTO_RUN_PREFIXES, key=len, reverse=True):
        want = prefix.split()
        if argv[: len(want)] == want:
            return (f"restricted execution tier (sandboxed): `{' '.join(want)}` — "
                    f"{AUTO_RUN_PREFIXES[prefix]}")
    return None


def _paths_inside(argv: list[str], workspace) -> bool:
    """**argv 里每个选项都在严格白名单内，且每个路径参数都解析在工作区内**（含通配 ⇒ 直接 False）。"""

    from pathlib import Path
    import posixpath
    from .workspace_safe import is_sensitive_credential_path

    if workspace is None or not argv:
        return False
    lead = posixpath.basename(str(argv[0])).lower()
    allowed_short_flags = _WRITE_SAFE_SHORT_FLAGS.get(lead)
    if allowed_short_flags is None:
        return False
    root = Path(workspace).expanduser()
    try:
        root = root.resolve()
    except OSError:
        return False
    after_double_dash = False
    for token in argv[1:]:
        text = str(token)
        if not after_double_dash and text == "--":
            after_double_dash = True
            continue
        if not after_double_dash and text.startswith("-"):
            # Strictly allow ONLY whitelisted pure boolean short flags (never `--...`,
            # never `-t`/`--target-directory`/`-S`/`--backup`, never attached values like `-t/outside`).
            if text.startswith("--") or len(text) < 2:
                return False
            if any(ch not in allowed_short_flags for ch in text[1:]):
                return False
            continue
        if _GLOB_RE.search(text):
            return False
        if is_sensitive_credential_path(text) is not None:
            return False
        candidate = Path(text)
        candidate = candidate if candidate.is_absolute() else root / candidate
        try:
            candidate.resolve().relative_to(root)
        except (ValueError, OSError):
            return False
    return True


def auto_run_write_reason(command: str, *, sandboxed: bool, workspace=None) -> Optional[str]:
    """**第二档**：受限档内的**工作区内写**能不能免问；⛔ 缺一条就 `None`。

    与第一档同一套硬门（在档里／无操作符／无 URL／无出网意图／无凭据或环境变量访问），
    **再加一条**"每个非开关参数都解析在工作区内"（含通配一律不放）。
    """

    if not sandboxed or workspace is None:
        return None
    text = str(command or "").strip()
    if not text or _OPERATOR_RE.search(text) or _URL_RE.search(text):
        return None
    try:
        argv = shlex.split(text)
    except ValueError:
        return None
    if not argv:
        return None
    from .risk import shell_egress_reason
    from .workspace_safe import is_credential_or_env_command

    if shell_egress_reason(text) is not None:
        return None
    if is_credential_or_env_command(text) is not None:
        return None
    for prefix in sorted(AUTO_RUN_WRITE_PREFIXES, key=len, reverse=True):
        want = prefix.split()
        if argv[: len(want)] != want:
            continue
        if not _paths_inside(argv, workspace):
            return None
        return (f"restricted execution tier (sandboxed, workspace-scoped write): "
                f"`{prefix}` — {AUTO_RUN_WRITE_PREFIXES[prefix]}")
    return None


def workspace_safe_shell_reason(
    command: str,
    *,
    sandboxed: bool,
    workspace=None,
    profile: str = "workspace_safe",
) -> Optional[str]:
    """Evaluate a shell command under the chosen workspace-safe profile (fail-closed)."""
    from .workspace_safe import PROFILE_WORKSPACE_SAFE, normalize_profile_name

    normalized = normalize_profile_name(profile)
    if normalized != PROFILE_WORKSPACE_SAFE:
        return None
    if not sandboxed or workspace is None:
        return None
    reason = auto_run_reason(command, sandboxed=True, workspace=workspace)
    if reason is not None:
        return reason
    return auto_run_write_reason(command, sandboxed=True, workspace=workspace)


def workspace_safe_status(
    *,
    config=None,
    engine=None,
    sandboxed: Optional[bool] = None,
) -> dict:
    """Query the active workspace-safe profile and bilingual boundary summary."""
    from .config import effective_workspace_safe_profile
    from .workspace_safe import (
        detect_engine_profile,
        get_workspace_safe_profile,
        host_sandbox_available,
    )

    profile_name = (
        detect_engine_profile(engine)
        if engine is not None
        else None
    ) or effective_workspace_safe_profile(config)
    prof = get_workspace_safe_profile(profile_name)
    avail = host_sandbox_available() if sandboxed is None else bool(sandboxed)
    return prof.as_dict(
        sandbox_available=avail,
        sandbox_active=bool(avail and prof.local_sandbox),
    )


__all__ = [
    "AUTO_RUN_PREFIXES",
    "AUTO_RUN_EXCLUDED",
    "AUTO_RUN_WRITE_PREFIXES",
    "AUTO_RUN_WRITE_EXCLUDED",
    "auto_run_reason",
    "auto_run_write_reason",
    "workspace_safe_shell_reason",
    "workspace_safe_status",
]
