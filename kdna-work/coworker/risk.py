"""Risk classes for tools — the intrinsic side-effect category that drives permission
gating (and, later in Phase 2, unattended Inbox routing).

This replaces the hardcoded ``WRITE_TOOLS`` / ``SHELL_TOOL`` name sets the permission engine
used to carry inline: risk is now a declared property a single ``classify`` reads.

A tool's *effective* risk = an optional user-local override (Phase 2) ?? the base
classification here. Built-in vetted tools are classified by name; anything else falls back
to its aisuite metadata (``requires_approval`` → external) or is treated as read.

**``egress`` vs ``external`` — the two "it left the machine" classes (阶段 17j).** They are
split by *who chooses where it goes*, not by how bad it is:

* ``external`` — the destination is **fixed by host configuration**: a connected service
  (connector / MCP server) with a declared target. The model picks the payload; a person can
  enumerate the destinations in advance, which is exactly what makes a target-bound standing
  rule ("always allow → this chat") meaningful.
* ``egress`` — the destination **or the query is chosen by the model at call time**, over a
  channel that is not bound to one named service (``web_fetch`` / ``web_search`` /
  ``browser_open_url`` / ``browser_read_url`` / ``research``). What leaves the machine cannot
  be enumerated ahead of time, and there is no stable target a standing rule could pin.

The consequence is deliberately asymmetric: an egress call does not change this machine, so
the read-only modes still allow it and an attended session still runs it without a card (the
fetch tools declare ``requires_approval=False`` on purpose). What it *does* require is that
**nobody can be surprised by it**, which is why an unattended session never auto-approves one
(see ``PermissionEngine.evaluate`` — the funnel, so no mode or config shortcut can skip it).
"""

from __future__ import annotations

import base64
import binascii
import os
import posixpath
import re
import shlex
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional


class RiskClass(str, Enum):
    READ = "read"  # no side effects — always allowed
    EGRESS = "egress"  # leaves the machine through a channel the *model* aims (URL / query)
    WRITE_LOCAL = "write_local"  # mutates the workspace — path-scoped + mode-gated
    EXEC = "exec"  # runs commands — mode-gated
    EXTERNAL = "external"  # side effects off the machine — the unattended Inbox hook


# Built-in tools whose risk is fixed by name (the old WRITE_TOOLS / SHELL_TOOL, as data).
WRITE_TOOLS = {"write_file", "replace_in_file", "apply_patch", "apply_unified_diff", "office_document"}
SHELL_TOOL = "run_shell"

# Egress channels, by name, each with the reason it is one — this is a *table*, the same shape
# as WRITE_TOOLS, so "which tool is an egress channel" is data a reviewer can read and a test
# can enumerate, not a condition sprinkled through the permission engine.
EGRESS_TOOLS: dict[str, str] = {
    # The URL is the model's, and the request itself leaves the machine (the host's SSRF guard
    # in `web/guard.py` constrains *where* it may reach; it does not make this a pure read).
    "web_fetch": "GETs a URL the model names",
    # The query is the model's — and queries in this product are routinely derived from the
    # document the person is working on, so this is the cheapest exfiltration path there is.
    "web_search": "sends a model-composed query to a search provider",
    "browser_open_url": "navigates the shared browser to a model-named URL",
    "browser_read_url": "GETs a URL the model names",
    # search → fetch top-N: both the query and every URL are the model's.
    "research": "search + fetch a model-composed query and its result URLs",
}

_BASE: dict[str, RiskClass] = {
    **{name: RiskClass.WRITE_LOCAL for name in WRITE_TOOLS},
    **{name: RiskClass.EGRESS for name in EGRESS_TOOLS},
    SHELL_TOOL: RiskClass.EXEC,
    "project_preview_start": RiskClass.EXEC,
    "project_preview": RiskClass.WRITE_LOCAL,
}

# ── 命令层面的外发（2026-09-27 第 51 回合，P1）────────────────────────────────────
#
# `EGRESS_TOOLS` 管的是**工具**；这里管的是**shell 命令行**。判据三件，任一命中就算
# "带出网意图"：① 命令行里出现 URL；② 第一个可执行名是出网程序（`curl`／`wget`／`ssh`…）；
# ③ `<程序> <子命令>` 是把内容送出去的那种（`git push`／`docker push`／`npm publish`…）。
#
# **它不是完备防护，只是把成本抬高一档**：判据读的是文本，绕过方式多得是（把 URL 拼出来、
# 换一个不在这张表里的程序、写成脚本再跑、`python -c` 里 import socket…）。它要解决的问题只有
# 一个——**让已知的出网外壳走不到"一次授权／白名单"那条捷径上**，从而落进红线①（外发永远逐条）。
# 表是数据：可读、可枚举、可测；改口径是一处改动，不是散在各处的条件。
SHELL_EGRESS_PROGRAMS: dict[str, str] = {
    "curl": "sends a request to a URL the model names",
    "wget": "fetches from / uploads to a URL the model names",
    "http": "sends a request to a URL the model names (httpie)",
    "https": "sends a request to a URL the model names (httpie)",
    "aria2c": "downloads a URL the model names",
    "nc": "opens a raw socket to a host the model names",
    "ncat": "opens a raw socket to a host the model names",
    "netcat": "opens a raw socket to a host the model names",
    "socat": "opens a raw connection to a host the model names",
    "telnet": "opens a raw session on a remote host",
    "ftp": "uploads to / fetches from a remote host",
    "tftp": "uploads to / fetches from a remote host",
    "ssh": "opens a session on a remote host",
    "scp": "copies files to/from a remote host",
    "sftp": "copies files to/from a remote host",
    "rsync": "syncs files to/from a remote host",
}

#: `<程序> <子命令>` 里"把工作区内容送出去"的那几种。读取类子命令**不在**表里
#: （`git remote -v`／`docker images`／`gh pr list` 不送东西出去）。
SHELL_EGRESS_SUBCOMMANDS: dict[tuple[str, str], str] = {
    ("git", "push"): "uploads commits to a remote",
    ("docker", "push"): "uploads an image to a registry",
    ("docker", "login"): "sends credentials to a registry",
    ("npm", "publish"): "uploads a package to a registry",
    ("pnpm", "publish"): "uploads a package to a registry",
    ("yarn", "publish"): "uploads a package to a registry",
    ("poetry", "publish"): "uploads a package to a registry",
    ("twine", "upload"): "uploads a package to a registry",
    ("gh", "release"): "uploads a release",
    ("openssl", "s_client"): "opens a TLS connection",
}

#: 出现即算"带 URL"（大小写不敏感）。要求 `://` 是刻意的：`example.com` 这种裸主机名到处都是，
#: 按 scheme 判能把误伤压到最低。
_URL_SCHEME_RE = re.compile(
    r"(?i)\b(?:https?|ftps?|sftp|ssh|git|wss?|tftp|smb|gopher|dict|ldaps?)://"
)

#: 包装器：`sudo curl …`／`env FOO=1 curl …` 剥掉之后才看得见真正的程序名。
_SHELL_WRAPPERS = frozenset(
    {"sudo", "doas", "env", "nohup", "setsid", "nice", "ionice", "time", "command", "exec", "xargs"}
)

_ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _shell_argv_segments(text: str) -> list[list[str]]:
    """把一行 shell 文本按操作符切成段，每段尽量词法拆开（拆不开就退化成空白切分）。"""
    segments: list[list[str]] = []
    for raw in re.split(r"[;&|\n\r]+", text):
        raw = raw.strip()
        if not raw:
            continue
        try:
            argv = shlex.split(raw)
        except ValueError:
            argv = raw.split()
        if argv:
            segments.append(argv)
    return segments


def _shell_leading_program(argv: list[str]) -> tuple[Optional[str], list[str]]:
    """`sudo env FOO=1 curl x` → (`curl`, [`x`]) —— 尽量剥掉包装器与前置赋值。

    ``sudo -u root curl`` 这种"旗标带参数"的写法仍可能剥不干净；那种情况靠 URL 那条判据兜底。
    """
    rest = list(argv)
    for _ in range(4):
        if not rest:
            return None, []
        name = posixpath.basename(str(rest[0]))
        if name not in _SHELL_WRAPPERS:
            return name, rest[1:]
        rest = rest[1:]
        while rest and (rest[0].startswith("-") or _ENV_ASSIGNMENT_RE.match(rest[0])):
            rest = rest[1:]
    return (posixpath.basename(str(rest[0])) if rest else None), (rest[1:] if rest else [])


def shell_egress_reason(command: Any) -> Optional[str]:
    """这条 **shell 命令**是不是"带出网意图"？返回一句可读理由，或 ``None``。

    三件判据任一命中：命令行里有 URL；第一个程序名在 `SHELL_EGRESS_PROGRAMS` 里；
    `<程序> <子命令>` 在 `SHELL_EGRESS_SUBCOMMANDS` 里。

    **它只是提高成本，不是完备防护**（见上面那张表的说明）：文本判据挡不住"把 URL 拼出来／
    换个程序／写脚本再跑"这些写法；反过来，本地命令只要**读到**一段 URL 文本也会被问一次——
    这个误伤是有意的保守。它的用途是让已知的出网外壳进不了"一次授权／白名单"。
    """
    if command is None:
        return None
    text = str(command)
    if not text.strip():
        return None
    found = _URL_SCHEME_RE.search(text)
    if found is not None:
        return f"carries a URL ({found.group(0).lower()}) — content can leave this machine"
    for argv in _shell_argv_segments(text):
        name, rest = _shell_leading_program(argv)
        if not name:
            continue
        reason = SHELL_EGRESS_PROGRAMS.get(name)
        if reason is not None:
            return f"{name}: {reason}"
        if rest:
            sub = SHELL_EGRESS_SUBCOMMANDS.get((name, rest[0]))
            if sub is not None:
                return f"{name} {rest[0]}: {sub}"
    return None


# A user-local override resolver: tool name -> RiskClass (or None to defer to the base).
# Wired in Phase 2 (mainly to relax MCP's conservative default); always None until then.
RiskOverrides = Callable[[str], Optional["RiskClass"]]


def classify(
    tool_name: str,
    metadata: Any = None,
    overrides: Optional[RiskOverrides] = None,
    *,
    arguments: Optional[dict[str, Any]] = None,
) -> RiskClass:
    """Effective risk of a tool call. ``overrides`` (user-local) wins, then the by-name base
    table (with argument-aware split for ``office_document`` read vs write actions), then
    aisuite metadata (`requires_approval` → external), else read."""
    args = arguments
    meta = metadata
    if args is None and isinstance(metadata, dict):
        args = metadata
        meta = None
    if overrides is not None:
        ov = overrides(tool_name)
        if ov is not None:
            return ov
    if tool_name == "office_document":
        action = str((args or {}).get("action") or "").strip().lower()
        if action in {"read_docx", "read_xlsx", "read_pptx", "read_pdf"}:
            return RiskClass.READ
        return RiskClass.WRITE_LOCAL
    if tool_name == "execute_goal":
        for key in ("verify_command", "verification_command"):
            val = (args or {}).get(key)
            if isinstance(val, str) and val.strip():
                return RiskClass.EXEC
    base = _BASE.get(tool_name)
    if base is not None:
        return base
    if getattr(meta, "category", None) == "mcp":
        # Approval trust and side effects are independent. Only host configuration
        # supplies this declaration; remote annotations never grant read access.
        effect = (getattr(meta, "metadata", None) or {}).get("effect")
        try:
            return RiskClass(effect)
        except (TypeError, ValueError):
            return RiskClass.EXTERNAL
    if bool(getattr(meta, "requires_approval", False)):
        return RiskClass.EXTERNAL
    return RiskClass.READ


def is_consequential(risk: RiskClass) -> bool:
    """Anything but a pure read needs the permission engine's attention."""
    return risk is not RiskClass.READ


#: What the read-only modes (discuss / plan) refuse: the classes that *change* something — this
#: machine, a file inside it, or a named external service. ``egress`` is deliberately absent
#: (阶段 17j): reading a public URL changes nothing here, so refusing it in plan mode would cost
#: a working capability (planning fetches) without protecting anything those modes exist to
#: protect. Its own gate is the unattended one, which the funnel applies to every allow.
READ_ONLY_MODE_REFUSED: frozenset[RiskClass] = frozenset(
    {RiskClass.WRITE_LOCAL, RiskClass.EXEC, RiskClass.EXTERNAL}
)

#: The whole vocabulary, single-sourced (阶段 17j). ``mcp.config.TOOL_EFFECTS`` and the MCP
#: effect coercion both read this, so a class added here cannot be silently coerced away by a
#: second, stale copy of the list — which is exactly what happened to `egress` before this.
RISK_VALUES: frozenset[str] = frozenset(member.value for member in RiskClass)


# --------------------------------------------------------------------------- #
# Hard floor — the enumerated catastrophic classes no mode or config can unlock
# --------------------------------------------------------------------------- #
#
# The 2026-09-19 adversarial audit showed the first implementation was a *textual*
# matcher: `bash -lc 'rm -rf $HOME'`, `x=/; rm -rf $x`, `timeout 5 rm -rf $HOME`,
# `rm -rf /tmp/..`, `rm -rf $HOME/.` and `… | base64 -d | bash` all reached the
# executor. The floor below is a **parser**: it normalises shell option clusters,
# unwraps the wrappers that can carry a command, tracks `VAR=value` assignments and
# shell positionals, resolves `~` / `$HOME` / `${HOME}` to the home identity, and
# realpath-normalises every delete target before deciding. See
# `tests/test_hard_floor_parsing.py` for the red→green catalogue.


@dataclass(frozen=True)
class HardFloorRule:
    """One enumerated catastrophic class. ``id`` is stable and appears in refusals."""

    id: str
    description: str


HARD_FLOOR_RULES: tuple[HardFloorRule, ...] = (
    HardFloorRule(
        "recursive_delete_protected_root",
        "recursive delete of the filesystem root, the home directory, or a top-level "
        "system directory",
    ),
    HardFloorRule("fork_bomb", "self-replicating process bomb / unbounded process spawn"),
    HardFloorRule("format_raw_device", "formatting, discarding or overwriting a raw device"),
    HardFloorRule(
        "pipe_remote_to_shell",
        "piping content fetched from the network (or an obfuscated/decoded blob) straight "
        "into a shell or interpreter",
    ),
    HardFloorRule(
        "pipe_root_listing_to_shell", "piping a root-level listing/stream into a shell"
    ),
)

_HARD_FLOOR_BY_ID = {rule.id: rule for rule in HARD_FLOOR_RULES}

# Command separators that start a new simple command. A pipeline is handled separately
# because "A | sh" is exactly what the pipe_* rules look for.
_SEGMENT_SEPARATORS = ";|&\n"
# Statement separators only: a pipeline must stay in one statement so the variable
# environment that feeds it is still visible to the whole pipeline.
_STATEMENT_SEPARATORS = ";&\n"
_PIPE_SEPARATORS = "|"

_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})

# Wrappers that carry another command. The value is ``(options that take a separate value,
# leading positionals that belong to the wrapper)`` — `timeout 5 rm …` has a duration
# positional, `sudo -u root bash` has an option *value*, and both used to hide the real
# command from the floor.
_WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    "sudo": (
        frozenset({"-u", "--user", "-g", "--group", "-p", "--prompt", "-C", "--close-from",
                   "-h", "--host", "-r", "--role", "-t", "--type", "-U", "--other-user",
                   "-R", "--chroot", "-D", "--chdir"}),
        0,
    ),
    "doas": (frozenset(), 0),
    "env": (frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}), 0),
    "nohup": (frozenset(), 0),
    "setsid": (frozenset(), 0),
    "time": (frozenset({"-o", "--output", "-f", "--format", "-a", "--append"}), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "ionice": (
        frozenset({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata", "--pid",
                   "--pgid", "--uid"}),
        0,
    ),
    "stdbuf": (frozenset({"-i", "-o", "-e"}), 0),
    "timeout": (frozenset({"-k", "--kill-after", "-s", "--signal"}), 1),
    "gtimeout": (frozenset({"-k", "--kill-after", "-s", "--signal"}), 1),
    "command": (frozenset(), 0),
    "builtin": (frozenset(), 0),
    "exec": (frozenset(), 0),
    "xargs": (
        frozenset({"-n", "-I", "-i", "-P", "-d", "-s", "-a", "-E", "-L", "-l", "-e"}),
        0,
    ),
}

# Wrappers whose `-c <payload>` argument is itself a command line the wrapper will run.
_PAYLOAD_WRAPPERS = frozenset({"su", "runuser", "at", "batch"})

_SHELL_INTERPRETERS = frozenset(
    {
        "sh", "bash", "zsh", "dash", "ksh", "python", "python3", "perl", "ruby", "node",
        "osascript", "php", "busybox",
    }
)
_FETCH_TOOLS = frozenset(
    {
        "curl", "wget", "fetch", "nc", "ncat", "netcat", "telnet", "aria2c", "http",
        "httpie", "ftp", "scp", "rsync",
    }
)
# Obscured content is the same hazard as fetched content: what reaches the interpreter was
# never visible to the person reading the command.
_DECODERS = frozenset(
    {"base64", "b64decode", "base32", "xxd", "uudecode", "openssl", "gunzip", "zcat",
     "unxz", "bzcat"}
)
_ROOT_STREAMERS = frozenset({"find", "ls", "tar", "cat", "dd", "tree", "du", "grep"})
_RAW_DEVICE = (
    r"/dev/(?:sd|hd|vd|nvme|disk|mmcblk|loop|mapper|dm-|rdisk|ada|da\d|sr\d|fd\d|cciss|zd)"
)

# A home directory is a directory, not a literal string: `~`, `$HOME` and `${HOME}` all
# denote the same identity, and every access-controlled path under it must be judged
# against that identity rather than against whatever `HOME` happens to hold at parse time.
# One sentinel segment keeps the "top-level directory" rule and the "is the home root"
# rule in agreement (`$HOME/..` collapses to `/`, `$HOME/code/..` collapses back to the
# sentinel) without inventing a fake host layout.
_HOME_SENTINEL = "/__kdna_home__"

_VAR_RE = re.compile(
    r"\$\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)\}"
    r"|\$(?P<plain>[A-Za-z_][A-Za-z0-9_]*)"
    r"|\$(?P<digit>[0-9])"
    r"|%(?P<pct>[A-Za-z_][A-Za-z0-9_]*)%"
)
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*")
_SUBSTITUTION_RE = re.compile(r"\$\((?P<dollar>[^()]*)\)|`(?P<tick>[^`]*)`")
_ENTIRE_SUBSTITUTION_RE = re.compile(r"^[\"']?\$\((?:[^()]*)\)[\"']?$|^[\"']?`[^`]*`[\"']?$")


def _basename(token: str) -> str:
    return token.rsplit("/", 1)[-1]


def _tokenize(chunk: str) -> list[str]:
    try:
        return shlex.split(chunk)
    except ValueError:
        return chunk.split()


def _split_top_level(text: str, separators: str) -> list[str]:
    """Split on separator characters that are **outside** quotes, ``$( )`` and backticks.

    Splitting the raw text would cut a shell payload in half — ``bash -c 'rm -rf /; echo done'``
    used to become two unbalanced fragments, neither of which parsed back to ``rm -rf /``
    (audit follow-up 2026-09-19). A separator only starts a new command when the shell itself
    would treat it as one.
    """
    parts: list[str] = []
    buffer: list[str] = []
    quote = ""
    backtick = False
    depth = 0
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            buffer.append(char)
            if char == "\\" and quote == '"' and index + 1 < len(text):
                buffer.append(text[index + 1])
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "'\"":
            quote = char
            buffer.append(char)
            index += 1
            continue
        if char == "\\" and index + 1 < len(text):
            buffer.append(text[index : index + 2])
            index += 2
            continue
        if text.startswith("$(", index):
            depth += 1
            buffer.append("$(")
            index += 2
            continue
        if char == "(" and depth:
            depth += 1
            buffer.append(char)
            index += 1
            continue
        if char == ")" and depth:
            depth -= 1
            buffer.append(char)
            index += 1
            continue
        if char == "`":
            backtick = not backtick
            buffer.append(char)
            index += 1
            continue
        if depth == 0 and not backtick and char in separators:
            parts.append("".join(buffer))
            buffer = []
            index += 1
            continue
        buffer.append(char)
        index += 1
    parts.append("".join(buffer))
    return parts


def _split_segments(command: str) -> list[list[str]]:
    """Split a command line into simple commands (on ``;``, ``&&``, ``||``, ``|``, newline)."""
    out: list[list[str]] = []
    for chunk in _split_top_level(command, _SEGMENT_SEPARATORS):
        chunk = chunk.strip()
        if not chunk:
            continue
        tokens = _tokenize(chunk)
        if tokens:
            out.append(tokens)
    return out


def _statements(command: str) -> list[list[str]]:
    """Split on statement separators only — ``A | B`` stays one statement."""
    out: list[list[str]] = []
    for chunk in _split_top_level(command, _STATEMENT_SEPARATORS):
        chunk = chunk.strip()
        if not chunk:
            continue
        tokens = _tokenize(chunk)
        if tokens:
            out.append(tokens)
    return out


def _is_assignment(token: str) -> bool:
    return bool(_ASSIGNMENT_RE.fullmatch(token))


def _strip_assignments(tokens: list[str], variables: dict[str, str]) -> list[str]:
    """Consume leading ``VAR=value`` words, recording them for later expansion."""
    rest = list(tokens)
    while rest and _is_assignment(rest[0]):
        name, value = rest.pop(0).split("=", 1)
        variables[name] = value
    return rest


def _shell_payload(tokens: list[str]) -> tuple[Optional[str], list[str]]:
    """``(payload, positional_args)`` for a shell invocation, or ``(None, [])``.

    Handles the option *clusters* the audit used to bypass the floor: ``-c`` is obvious,
    but ``-lc``/``-cl``/``-ec`` mean the same thing and the payload is still the next word.
    """
    for index in range(1, len(tokens)):
        token = tokens[index]
        if token == "--" or not token.startswith("-") or len(token) < 2:
            continue
        if token.startswith("--"):
            continue
        if "c" not in token[1:]:
            continue
        if index + 1 >= len(tokens):
            return None, []
        return tokens[index + 1], tokens[index + 2 :]
    return None, []


def _command_head(
    tokens: list[str],
    variables: Optional[dict[str, str]] = None,
    *,
    stop_at_shell: bool = False,
) -> list[str]:
    """The executable that actually runs, after assignments and wrappers are peeled off.

    ``stop_at_shell`` returns the shell's own argv instead of descending into its ``-c``
    payload — the caller wants the payload text itself (to scan *all* of its statements).
    """
    variables = {} if variables is None else variables
    tokens = _strip_assignments(list(tokens), variables)
    for _ in range(12):
        if not tokens:
            return tokens
        head = _basename(tokens[0])
        if head in _SHELLS:
            if stop_at_shell:
                return tokens
            payload, positional = _shell_payload(tokens)
            if payload is None:
                return tokens
            inner = dict(variables)
            for position, value in enumerate(positional):
                inner[str(position)] = value
            # `sh -c 'rm -rf $0' /` — the shell's positionals are part of the command's
            # variable environment, so the caller must see them too (the target check that
            # follows unwraps reads the same dict).
            variables.update(inner)
            statements = _statements(payload)
            if statements:
                return _command_head(statements[0], inner)
            return _tokenize(payload)
        if head in _PAYLOAD_WRAPPERS:
            payload = tokens[tokens.index("-c") + 1] if "-c" in tokens[:-1] else None
            if payload is None:
                return tokens
            inner = dict(variables)
            statements = _statements(payload)
            if statements:
                return _command_head(statements[0], inner)
            return _tokenize(payload)
        spec = _WRAPPERS.get(head)
        if spec is None:
            return tokens
        value_options, positionals = spec
        tokens = tokens[1:]
        skipped = 0
        while tokens:
            token = tokens[0]
            if token == "--":
                tokens = tokens[1:]
                break
            if token.startswith("-") and len(token) > 1:
                name = token.split("=", 1)[0]
                tokens = tokens[1:]
                if name in value_options and "=" not in token and tokens:
                    tokens = tokens[1:]
                continue
            if skipped < positionals:
                tokens = tokens[1:]
                skipped += 1
                continue
            break
        tokens = _strip_assignments(tokens, variables)
    return tokens


def _collapse(path: str) -> str:
    """Lexical realpath normalisation: ``//`` → ``/``, ``/tmp/..`` → ``/``."""
    collapsed = posixpath.normpath(path)
    while collapsed.startswith("//"):
        collapsed = collapsed[1:]
    return collapsed if collapsed else "/"


def _substitute(token: str, variables: dict[str, str]) -> str:
    """Expand the variables the floor actually knows the value of.

    ``HOME`` becomes the home sentinel (so a rewritten ``$HOME`` cannot smuggle a path in),
    a same-command assignment or shell positional is substituted verbatim, and anything
    else stays unresolved — the floor never guesses a value it does not have.
    """

    def replace(match: re.Match[str]) -> str:
        name = (
            match.group("braced")
            or match.group("plain")
            or match.group("digit")
            or match.group("pct")
        )
        if name == "HOME":
            return _HOME_SENTINEL
        if name in variables:
            return str(variables[name])
        return match.group(0)

    return _VAR_RE.sub(replace, token)


def _glob_base(token: str) -> Optional[str]:
    for suffix in ("/*", "/.*"):
        if token.endswith(suffix):
            return token[: -len(suffix)]
    return None


def _home_roots(variables: dict[str, str]) -> set[str]:
    roots = {_HOME_SENTINEL}
    home = variables.get("HOME") or os.environ.get("HOME") or ""
    if isinstance(home, str) and home.startswith("/") and home.count("/") >= 2:
        roots.add(_collapse(home))
    return roots


def _is_protected_root_target(token: str, variables: Optional[dict[str, str]] = None) -> bool:
    """True for the root, the home directory and top-level system directories.

    Judged *after* normalisation: ``//``, ``/tmp/..``, ``/etc/..``, ``~/``, ``~/.``,
    ``${HOME}``, ``$HOME/code/..`` and an assignment-fed ``$x`` are all the same targets as
    the plainly-spelled ones. A deeper path (``/tmp/probe``, ``/Users/x/code``, ``./build``,
    ``$HOME/code/x/node_modules``) never matches.
    """
    variables = {} if variables is None else variables
    token = token.strip().strip("'\"")
    if not token:
        return False
    roots = _home_roots(variables)
    glob_base = _glob_base(token)
    if glob_base is not None:
        # `/*`, `$HOME/*`, `~/*` — everything under a protected root.
        if glob_base in {"", "/", "//"}:
            return True
        token = glob_base
    if token == "~" or token.startswith("~/"):
        token = _HOME_SENTINEL + token[1:]
    token = _substitute(token, variables)
    if not token.startswith("/"):
        return False
    collapsed = _collapse(token)
    if collapsed in roots:
        return True
    if collapsed == "/":
        return True
    parts = [part for part in collapsed.split("/") if part]
    return len(parts) == 1


def _rm_targets_are_protected(tokens: list[str], variables: Optional[dict[str, str]] = None) -> bool:
    variables = {} if variables is None else variables
    argv = _command_head(tokens, variables)
    if not argv or _basename(argv[0]) != "rm":
        return False
    recursive = False
    targets: list[str] = []
    for token in argv[1:]:
        if token == "--":
            continue
        if token == "--no-preserve-root":
            return True
        if token.startswith("--"):
            recursive |= token[2:] in {"recursive", "dir"}
            continue
        if token.startswith("-") and len(token) > 1:
            recursive |= "r" in token[1:] or "R" in token[1:]
            continue
        targets.append(token)
    # Both `rm -r /` and `rm -rf /` delete; recursion is the trigger.
    return recursive and any(
        _is_protected_root_target(target, variables) for target in targets
    )


def _find_deletes_a_protected_root(
    tokens: list[str], variables: Optional[dict[str, str]] = None
) -> bool:
    variables = {} if variables is None else variables
    argv = _command_head(tokens, variables)
    if not argv or _basename(argv[0]) != "find":
        return False
    if not any(token == "-delete" or token.startswith("-exec") for token in argv[1:]):
        return False
    return any(
        _is_protected_root_target(token, variables)
        for token in argv[1:]
        if not token.startswith("-")
    )


def _formats_a_raw_device(tokens: list[str], variables: Optional[dict[str, str]] = None) -> bool:
    argv = _command_head(tokens, variables)
    if not argv:
        return False
    head = _basename(argv[0])
    rest = argv[1:]
    if head.startswith("mkfs") or head in {"wipefs", "blkdiscard", "newfs", "mke2fs"}:
        return True
    if head in {"shred", "fdisk", "sfdisk", "cfdisk", "parted", "sgdisk", "gdisk"}:
        return any("/dev/" in token for token in rest)
    if head == "dd":
        for token in rest:
            for prefix in ("of=", "of "):
                if token.startswith(prefix):
                    target = _collapse(_substitute(token[len(prefix) :], variables))
                    if re.match(_RAW_DEVICE + r"(?:$|/)", target):
                        return True
    return False


def _pipe_rule_for(command: str, variables: Optional[dict[str, str]] = None) -> Optional[str]:
    variables = {} if variables is None else variables
    parts = [part for part in _split_top_level(command, _PIPE_SEPARATORS) if part.strip()]
    if len(parts) < 2:
        return None
    for left, right in zip(parts, parts[1:]):
        right_head = _command_head(_tokenize(right.strip()), dict(variables))
        if not right_head:
            continue
        if _basename(right_head[0]) not in _SHELL_INTERPRETERS:
            continue
        left_head = _command_head(_tokenize(left.strip()), dict(variables))
        if not left_head:
            continue
        producer = _basename(left_head[0])
        if producer in _FETCH_TOOLS or producer in _DECODERS:
            return "pipe_remote_to_shell"
        if producer in _ROOT_STREAMERS and any(
            _is_protected_root_target(token, variables) for token in left_head[1:]
        ):
            return "pipe_root_listing_to_shell"
    return None


def _decode_literal(text: str) -> Optional[str]:
    """Decode a literal base64/hex blob when the command carries one, else ``None``."""
    candidate = text.strip().strip("'\"")
    if len(candidate) < 8 or not re.fullmatch(r"[A-Za-z0-9+/=_-]+", candidate):
        return None
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            decoded = decoder(candidate, validate=False)
        except (binascii.Error, ValueError):
            continue
        try:
            return decoded.decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001 — a blob that is not text is not a command
            continue
    return None


def _decoded_payloads(command: str) -> list[str]:
    """Decoded text of every ``echo <blob> | <decoder>`` stage *in a pipeline ending in a shell*.

    Displaying a decoded blob (``echo … | base64 -d``) is ordinary work and stays allowed;
    only a decoded blob that is then handed to an interpreter is the hazardous shape.
    """
    parts = [part for part in _split_top_level(command, _PIPE_SEPARATORS) if part.strip()]
    if len(parts) < 3:
        return []
    tail_head = _command_head(_tokenize(parts[-1].strip()))
    if not tail_head or _basename(tail_head[0]) not in _SHELL_INTERPRETERS:
        return []
    out: list[str] = []
    for left, right in zip(parts[:-1], parts[1:]):
        right_head = _command_head(_tokenize(right.strip()))
        if not right_head or _basename(right_head[0]) not in _DECODERS:
            continue
        left_head = _command_head(_tokenize(left.strip()))
        if not left_head or _basename(left_head[0]) not in {"echo", "printf"}:
            continue
        decoded = _decode_literal(" ".join(left_head[1:]))
        if decoded:
            out.append(decoded)
    return out


def _shell_executes_a_substitution(command: str) -> bool:
    """True when a shell runs the *output* of a pipeline it cannot show us.

    ``bash -c "$(curl … | base64 -d)"`` hands the decoded bytes to the interpreter: the
    payload the person reads is not the payload that runs.
    """
    for statement in _statements(command):
        head = _strip_assignments(list(statement), {})
        if not head or _basename(head[0]) not in _SHELLS:
            continue
        payload, _ = _shell_payload(statement)
        if payload is None or not _ENTIRE_SUBSTITUTION_RE.match(payload.strip()):
            continue
        match = _SUBSTITUTION_RE.search(payload)
        if match is None:
            continue
        body = match.group("dollar") or match.group("tick") or ""
        if any(
            _basename(head[0]) in _DECODERS
            for head in (
                _command_head(_tokenize(part.strip()))
                for part in _split_top_level(body, _PIPE_SEPARATORS)
            )
            if head
        ):
            return True
    return False


def _substitution_bodies(command: str) -> list[str]:
    return [
        match.group("dollar") or match.group("tick") or ""
        for match in _SUBSTITUTION_RE.finditer(command)
    ]


def _scan(command: str, depth: int = 0) -> Optional[str]:
    """The rule id ``command`` matches at this nesting level, or ``None``."""
    if depth > 3:
        return None
    variables: dict[str, str] = {}

    pipe_rule = _pipe_rule_for(command, variables)
    if pipe_rule is not None:
        return pipe_rule

    for segment in _split_segments(command):
        if _rm_targets_are_protected(segment, variables) or _find_deletes_a_protected_root(
            segment, variables
        ):
            return "recursive_delete_protected_root"
        if _formats_a_raw_device(segment, variables):
            return "format_raw_device"
        # A shell payload is a command line of its own, and `_command_head` only follows its
        # FIRST statement. `bash -c 'cd /tmp; rm -rf $HOME'` must be judged on every
        # statement, so hand the whole payload back to the scanner.
        shell = _command_head(segment, dict(variables), stop_at_shell=True)
        if shell and _basename(shell[0]) in _SHELLS:
            payload, _positional = _shell_payload(shell)
            if payload:
                rule = _scan(payload, depth + 1)
                if rule is not None:
                    return rule

    # Command substitutions run the *inner* command line: judge it as one.
    for body in _substitution_bodies(command):
        rule = _scan(body, depth + 1)
        if rule is not None:
            return rule

    if _shell_executes_a_substitution(command):
        return "pipe_remote_to_shell"

    # `echo <blob> | base64 -d` handed to a shell: decode the literal and judge the result.
    for decoded in _decoded_payloads(command):
        rule = _scan(decoded, depth + 1)
        if rule is not None:
            return rule
    return None


_FORK_BOMB_PATTERNS = (
    re.compile(r"[A-Za-z_:][A-Za-z0-9_:]*\s*\(\s*\)\s*\{[^}]*\|[^}]*&[^}]*\}"),
    re.compile(r"while\s+(?:true|:)\s*;?\s*do[^;]{0,80}&\s*[^;]{0,60}done"),
    re.compile(r"while\s+(?:True|1)\s*:[^\n]{0,80}os\.fork\s*\("),
)

# Conservative textual fallbacks for command lines shlex cannot parse (unbalanced quotes,
# exotic quoting). The rm pattern is anchored to a command position so that text merely
# *quoting* `rm -rf /` (for example `echo "rm -rf /"`) is not floored.
_FALLBACK_RECURSIVE_DELETE = re.compile(
    r"(?:^|[;&|]\s*|\bdo\s+|\bthen\s+)"
    r"(?:sudo\s+|nohup\s+|command\s+|env\s+\S+\s+|timeout\s+\S+\s+)?"
    r"(?:[^\s;&|]*/)?rm\s+(?:-[A-Za-z-]+\s+)*(?:--\s+)?"
    r"(?:/{1,2}(?:\.)?|~|\$HOME|\$\{HOME\})(?:/(?:\.|\*|\.\*))?\s*(?:$|[;&|])"
)
_FALLBACK_RAW_DEVICE = (
    re.compile(r">\s*" + _RAW_DEVICE),
    re.compile(r"\bdd\b[^;&|\n]*\bof=/dev/"),
    re.compile(r"(?:^|[;&|]\s*)(?:[^\s;&|]*/)?(?:mkfs|wipefs|blkdiscard)[\w.]*\b"),
)
_FALLBACK_PIPE_TO_SHELL = re.compile(
    r"(?:^|[;&|]\s*)(?:[^\s;&|]*/)?(?:curl|wget|fetch|nc|ncat|netcat|base64|xxd|uudecode)\b"
    r"[^|]*\|\s*(?:sudo\s+)?(?:sh|bash|zsh|dash|ksh|python3?|perl|ruby|node)\b"
)


def hard_floor_rule(command: str) -> Optional[HardFloorRule]:
    """The catastrophic rule this command matches, or ``None``.

    The signature is intentionally ``(command)`` only: there is no parameter, policy,
    workspace setting or user preference that relaxes the floor. Callers use it as a veto,
    never as advice. The command is *parsed* (see the module note above), not pattern-matched
    against the literal text a person happened to type.
    """
    if command is None:
        return None
    text = str(command)
    if not text.strip():
        return None

    for pattern in _FORK_BOMB_PATTERNS:
        if pattern.search(text):
            return _HARD_FLOOR_BY_ID["fork_bomb"]

    rule_id = _scan(text)
    if rule_id is not None:
        return _HARD_FLOOR_BY_ID[rule_id]

    if _FALLBACK_RECURSIVE_DELETE.search(text):
        return _HARD_FLOOR_BY_ID["recursive_delete_protected_root"]
    if any(pattern.search(text) for pattern in _FALLBACK_RAW_DEVICE):
        return _HARD_FLOOR_BY_ID["format_raw_device"]
    if _FALLBACK_PIPE_TO_SHELL.search(text):
        return _HARD_FLOOR_BY_ID["pipe_remote_to_shell"]
    return None
def is_hard_floored(command: str) -> bool:
    return hard_floor_rule(command) is not None
