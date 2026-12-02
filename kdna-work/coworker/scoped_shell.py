"""Bounded shell operand parser shared by folder and same-class grants.

This is an authorization classifier, not an OS sandbox. Only known literal
read forms (and the folder grant's existing mkdir/touch forms) qualify. Unknown
options, executable paths, expansion, and indirect command semantics ask again.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional, Sequence


@dataclass(frozen=True)
class CommandScope:
    cwd: str
    paths: tuple[str, ...]
    executables: tuple[str, ...]


# Only flags whose arguments cannot introduce a second path or an action.
_LITERAL_FLAGS = {
    "cat": "AbenstuvET",
    "wc": "clmwL",
    "ls": "aAbBcCdDfFgGhHiklmnopqQrSstTuUvwx1",  # no -L/-R symlink traversal
    "od": "abcdfhilosxv",
    "grep": "EFGHhILVabcilnoqsvwx",  # no recursion, -f, or option-valued paths
    "diff": "abBiqsuw",  # no recursion or external diff program
    "sort": "bdfgMhnrRuV",  # no -o/--output or --files0-from
    "uniq": "cdiu",
    "mkdir": "p",
    "touch": "acm",
}
_TRUSTED_BINARY_DIRS = {Path("/bin").resolve(), Path("/usr/bin").resolve()}


def _operands(argv: list[str], *, allow_creators: bool) -> Optional[list[str]]:
    program, args = argv[0], argv[1:]
    if program in {"echo", "true"}:
        return [] if program == "echo" or not args else None
    if program == "pwd":
        return ["."] if not args or args in [["-P"], ["-L"]] else None
    if program == "sed":
        # sed scripts may execute/read/write arbitrary paths. Admit only numeric printing.
        if len(args) < 3 or args[0] != "-n" or not re.fullmatch(r"\d+(?:,\d+)?p", args[1]):
            return None
        return args[2:] if all(not a.startswith("-") for a in args[2:]) else None
    if program in {"head", "tail"}:
        operands: list[str] = []
        i = 0
        while i < len(args):
            arg = args[i]
            if arg == "--":
                operands.extend(args[i + 1:])
                break
            if arg in {"-n", "-c"}:
                i += 1
                if i == len(args) or not re.fullmatch(r"[+-]?\d+", args[i]):
                    return None
            elif arg.startswith("-"):
                if not re.fullmatch(r"-(?:[nc])?\d+", arg) and arg not in {"-q", "-v"}:
                    return None
            else:
                operands.append(arg)
            i += 1
        return operands or None
    flags = _LITERAL_FLAGS.get(program)
    if flags is None or (program in {"mkdir", "touch"} and not allow_creators):
        return None
    operands = []
    options = True
    for arg in args:
        if options and arg == "--":
            options = False
        elif options and arg.startswith("-"):
            if len(arg) < 2 or any(c not in flags for c in arg[1:]):
                return None
        else:
            operands.append(arg)
    if program == "uniq" and len(operands) != 1:
        return None  # the second positional operand is an output file
    if program == "grep":
        operands = operands[1:]  # first positional argument is the pattern, never a filename
    if program == "ls" and not operands:
        operands = ["."]
    return operands or None


def command_scope(
    command: str,
    *,
    roots: Sequence[Path],
    cwd: str | Path,
    env: Optional[Mapping[str, str]] = None,
    allow_creators: bool = False,
    require_cwd_inside: bool = False,
) -> Optional[CommandScope]:
    """Resolve every literal operand against the executor's current cwd, fail closed.

    ``roots`` must already be canonical host-owned grants; do not re-resolve a
    root symlink here and silently follow its retargeting outside the old grant.
    The result is recalculated for every grant and every attempted reuse.
    """
    from .permissions import is_credential_like
    from .risk import hard_floor_rule, shell_egress_reason
    from .same_class_exec import _scan_segments

    environment = env if env is not None else {"PATH": os.environ.get("PATH", "")}
    if any(environment.get(key) for key in ("BASH_ENV", "ENV", "LD_PRELOAD", "DYLD_INSERT_LIBRARIES")):
        return None
    if not roots or not cwd or any(c in command for c in ("$", "`", "~", "*", "?", "[", "]", "{", "}", "\\", "\n", "\r", "\x00")):
        return None
    if is_credential_like(command) or hard_floor_rule(command) or shell_egress_reason(command):
        return None
    segments, _ = _scan_segments(command)
    if not segments:
        return None
    try:
        argvs = [shlex.split(segment) for segment in segments]
        current = Path(cwd).resolve()
        if not all(argvs):
            return None
        changed_cwd = argvs[0][0] == "cd"
        if changed_cwd:
            # A failed `cd ...; next` runs next in the old directory. Do not infer its scope.
            if len(argvs[0]) != 2 or ";" in command or argvs[0][1].startswith("-"):
                return None
            raw_target = argvs[0][1]
            target = Path(raw_target)
            # Bare relative names consult CDPATH; `..` uses bash's logical cwd
            # and can disagree with realpath across symlinks. Their scope is unknown.
            if ".." in target.parts or (not target.is_absolute() and raw_target != "." and not raw_target.startswith("./")):
                return None
            current = (target if target.is_absolute() else current / target).resolve()
            if not current.is_dir():
                return None
            argvs = argvs[1:]
        if not argvs:
            return None
        def inside(path: Path) -> bool:
            return any(path == root or root in path.parents for root in roots)
        if (require_cwd_inside or changed_cwd) and not inside(current):
            return None
        paths: list[str] = []
        executables: list[str] = []
        for argv in argvs:
            program = argv[0]
            if "/" in program or "=" in program:
                return None  # basename alone is never an executable identity
            operands = _operands(argv, allow_creators=allow_creators)
            if operands is None:
                return None
            # PATH lookup is host-owned, not derived from model text. A project-local
            # lookalike named `cat` is not the system reader that this parser understands.
            binary = shutil.which(program, path=environment.get("PATH", ""))
            if not binary:
                return None
            executable = Path(binary).resolve()
            if executable.parent not in _TRUSTED_BINARY_DIRS:
                return None
            executables.append(str(executable))
            for operand in operands:
                if not operand or operand == "-":
                    return None  # stdin / implicit targets are not a directory grant
                path = Path(operand)
                target = (path if path.is_absolute() else current / path).resolve()
                if not inside(target):
                    return None
                paths.append(str(target))
        # A folder outside cwd does not authorize an otherwise unrelated command.
        if not paths and not inside(current):
            return None
        return CommandScope(str(current), tuple(paths), tuple(executables))
    except (OSError, RuntimeError, ValueError):
        return None
