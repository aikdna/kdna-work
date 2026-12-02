"""Bounded, zero-filter workspace change tracker for turn-level checkpoints and diffs.

Design invariants:
1. Pure Python ``os.scandir(follow_symlinks=False)`` single-pass traversal with
   hard pre-descent directory pruning (never enters ``.git``, ``node_modules``,
   ``DerivedData``, ``target``, ``.venv``, ``vendor``, etc.).
2. Hard scan bounds (``MAX_FILES = 10_000``, ``MAX_SCAN_MS = 350``,
   ``MAX_FILE_BYTES = 2 * 1024 * 1024``) so huge repositories never hang a turn;
   when any bound trips, the scan halts immediately and marks ``truncated=True``
   honestly instead of guessing.
3. Binary & oversized files (``> 2 MiB``, first 8 KiB containing NUL ``\\x00``,
   or known binary/office extensions such as ``.docx/.xlsx/.pptx/.pdf/.png/.zip/.kdna``)
   are marked ``is_binary=True``: their add/modify/delete events, byte sizes, and
   SHA-256 digests are still tracked, while text diffing is skipped cleanly.
4. Zero malicious Git filter execution: workspace scans and diffs read files
   directly in Python. When a large-repo fallback reads a ``HEAD`` baseline from
   Git, it invokes Git exclusively with hooks, external diff, fsmonitor, textconv,
   and LFS smudge/clean filters disabled.
"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

#: Directory names hard-pruned *before* descending during workspace scans.
PRUNED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        "DerivedData",
        "target",
        ".venv",
        "venv",
        "__pycache__",
        ".coworker",
        ".pytest_cache",
        ".next",
        "dist",
        "build",
        ".build",
        ".worktrees",
        ".cache",
        "Pods",
        "vendor",
    }
)

#: Hard upper bounds to prevent stalling on giant repositories.
MAX_FILES: int = 10_000
MAX_SCAN_MS: int = 350
MAX_FILE_BYTES: int = 2 * 1024 * 1024  # 2 MiB
BINARY_PROBE_BYTES: int = 8 * 1024  # 8 KiB

#: Thresholds for lazy in-memory pre-shell baseline caching on small workspaces.
SMALL_WORKSPACE_MAX_FILES: int = 2_000
SMALL_WORKSPACE_MAX_BYTES: int = 32 * 1024 * 1024  # 32 MiB

#: Extensions treated as binary upfront (still tracked for add/mod/del & SHA-256).
BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".docx",
        ".xlsx",
        ".pptx",
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".bmp",
        ".tiff",
        ".tif",
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".kdna",
        ".mp3",
        ".mp4",
        ".mov",
        ".avi",
        ".mkv",
        ".wav",
        ".flac",
        ".ogg",
        ".wasm",
        ".pyc",
        ".pyo",
        ".so",
        ".dylib",
        ".dll",
        ".exe",
        ".bin",
        ".sqlite",
        ".sqlite3",
        ".db",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
    }
)

#: Strictly isolated environment variables for every subprocess Git invocation.
SAFE_GIT_ENV: dict[str, str] = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_PAGER": "cat",
    "GIT_SSH_COMMAND": "false",
    "GIT_ASKPASS": "true",
    "GIT_EDITOR": "false",
    "GIT_SEQUENCE_EDITOR": "false",
}

#: Inherited Git env vars stripped from ``os.environ`` (and blocked from untrusted ``extra``).
_STRIPPED_GIT_ENV_KEYS: frozenset[str] = frozenset(
    {
        "GIT_CONFIG",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_EXTERNAL_DIFF",
        "GIT_TEMPLATE_DIR",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_EDITOR",
        "GIT_SEQUENCE_EDITOR",
        "GIT_SSH",
        "GIT_SSH_COMMAND",
        "GIT_SSH_VARIANT",
        "GIT_EXEC_PATH",
        "GIT_ASKPASS",
        "GIT_PAGER",
        "GIT_INDEX_FILE",
        "GIT_PROXY_COMMAND",
        "GIT_ALLOW_PROTOCOL",
        "GIT_ATTR_SOURCE",
        "GIT_DIFF_OPTS",
        "GIT_NAMESPACE",
        "GIT_GRAFT_FILE",
        "GIT_REPLACE_REF_BASE",
        "GIT_SHALLOW_FILE",
        "GIT_CEILING_DIRECTORIES",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
        "GIT_SUPER_PREFIX",
        "GIT_PREFIX",
    }
)

_STRIPPED_GIT_ENV_PREFIXES: tuple[str, ...] = (
    "GIT_CONFIG_KEY_",
    "GIT_CONFIG_VALUE_",
)

#: Explicit caller-supplied keys allowed via ``extra`` even though stripped from ``os.environ``
#: (e.g. ``WorktreeManager.merge_preview`` uses an ephemeral temporary ``GIT_INDEX_FILE``).
_ALLOWED_EXTRA_GIT_ENV_KEYS: frozenset[str] = frozenset({"GIT_INDEX_FILE"})

#: Safe Git invocation flags that disable every repository-controlled hook/filter/driver/submodule.
SAFE_GIT_FLAGS: tuple[str, ...] = (
    "--no-pager",
    "--no-replace-objects",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "diff.external=",
    "-c",
    "diff.ignoreSubmodules=all",
    "-c",
    "status.submoduleSummary=false",
    "-c",
    "submodule.recurse=false",
    "-c",
    "core.pager=cat",
    "-c",
    "core.sshCommand=false",
    "-c",
    "core.askPass=true",
    "-c",
    "core.editor=false",
    "-c",
    "core.sequenceEditor=false",
    "-c",
    "sequence.editor=false",
    "-c",
    "core.alternateRefsCommand=",
    "-c",
    "core.gitProxy=",
    "-c",
    "commit.gpgSign=false",
    "-c",
    "tag.gpgSign=false",
    "-c",
    "push.gpgSign=false",
    "-c",
    "gpg.program=false",
    "-c",
    "gpg.openpgp.program=false",
    "-c",
    "gpg.ssh.program=false",
    "-c",
    "gpg.ssh.defaultKeyCommand=",
    "-c",
    "gpg.x509.program=false",
    "-c",
    "filter.lfs.process=",
    "-c",
    "filter.lfs.clean=",
    "-c",
    "filter.lfs.smudge=",
    "-c",
    "filter.lfs.required=false",
    "-c",
    "core.attributesFile=/dev/null",
    "-c",
    "credential.helper=",
    "-c",
    "credential.askPass=true",
    "-c",
    "protocol.allow=never",
    "-c",
    "protocol.file.allow=user",
    "-c",
    "protocol.ext.allow=never",
)

#: Zero-execution flags for the read-only ``git config`` probe itself.
_GIT_CONFIG_PROBE_FLAGS: tuple[str, ...] = (
    "--no-pager",
    "--no-replace-objects",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.pager=cat",
    "-c",
    "pager.config=false",
)

#: POSIX ERE matching every Git config namespace capable of executing external commands or
#: overriding submodule/protocol/signing isolation.
_DANGEROUS_GIT_CONFIG_REGEX: str = (
    r"^("
    r"(filter|diff|merge|gpg|credential|difftool|mergetool|pager|protocol|submodule|alias)\."
    r"|remote\..*\.(uploadpack|receivepack|proxy)$"
    r"|core\.(hookspath|fsmonitor|pager|sshcommand|editor|sequenceeditor|attributesfile|askpass|alternaterefscommand|gitproxy|unsetenv)$"
    r"|sequence\.editor$"
    r"|(commit|tag|push)\.gpgsign$"
    r"|uploadpack\.packobjectshook$"
    r"|sendemail\.sendmailcmd$"
    r")"
)

#: POSIX ERE matching conditional ``[includeIf "<cond>"] path = ...`` directives.
_INCLUDEIF_PATH_REGEX: str = r"^includeif\..*\.path$"
#: Combined POSIX ERE matching dangerous keys AND conditional include directives in one pass.
_INCLUDEIF_FILE_COMBINED_REGEX: str = f"({_DANGEROUS_GIT_CONFIG_REGEX}|{_INCLUDEIF_PATH_REGEX})"
#: Hard safety bounds for unconditional conditional-include recursion (fail-closed on overflow).
_MAX_INCLUDEIF_DEPTH: int = 12
_MAX_INCLUDEIF_FILES: int = 64

_TIME_CHECK_INTERVAL = 16


# --------------------------------------------------------------------------- #
# Strict symlink & containment guards
# --------------------------------------------------------------------------- #


def _normalize_os_root_alias(path: Path) -> Path:
    """Normalize macOS top-level OS aliases (/var, /tmp, /etc -> /private/...) without resolving deeper symlinks."""
    if sys.platform != "darwin":
        return path
    raw = str(path)
    for prefix in ("/var", "/tmp", "/etc"):
        if raw == prefix or raw.startswith(prefix + "/"):
            return Path("/private" + raw)
    return path


def has_any_symlink_ancestor(target: str | Path, *, check_final: bool = True) -> bool:
    """Return ``True`` if any path component from filesystem root to ``target`` is a symlink (fail-closed)."""
    text = str(target or "")
    if not text or "\x00" in text:
        return True
    try:
        raw = Path(text).expanduser()
        if ".." in raw.parts:
            return True
        if not raw.is_absolute():
            raw = _normalize_os_root_alias(Path.cwd()) / raw
        else:
            raw = _normalize_os_root_alias(raw)
        if ".." in raw.parts:
            return True
    except OSError:
        return True

    parts = raw.parts
    if not parts:
        return True
    cur = Path(parts[0])
    tail = parts[1:]
    limit = len(tail) if check_final else max(0, len(tail) - 1)
    for idx in range(limit):
        cur = cur / tail[idx]
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            break
        except OSError:
            return True
        if stat.S_ISLNK(st.st_mode):
            return True
    return False


def has_symlink_component(
    root: str | Path,
    target: str | Path,
    *,
    check_final: bool = True,
) -> bool:
    """Return ``True`` if ``target`` escapes ``root`` or traverses any symlink component (fail-closed).

    Performs per-segment ``lstat`` verification from ``root.resolve()`` down to ``target``
    (including every parent directory and, when ``check_final=True``, ``target`` itself) and
    additionally confirms that ``target.resolve(strict=False)`` stays within ``root.resolve()``.
    """
    root_text = str(root or "")
    target_text = str(target or "")
    if not root_text or not target_text or "\x00" in root_text or "\x00" in target_text:
        return True
    try:
        root_raw = Path(root_text).expanduser()
        root_resolved = root_raw.resolve()
        target_raw = Path(target_text).expanduser()
    except OSError:
        return True

    if ".." in target_raw.parts:
        return True

    if target_raw.is_absolute():
        norm_target = _normalize_os_root_alias(target_raw)
        rel: Optional[Path] = None
        try:
            rel = norm_target.relative_to(root_resolved)
        except ValueError:
            norm_root = _normalize_os_root_alias(root_raw)
            if norm_root.is_absolute():
                try:
                    rel = norm_target.relative_to(norm_root)
                except ValueError:
                    rel = None
        if rel is None:
            return True
        rel_parts = [p for p in rel.parts if p not in ("", ".")]
    else:
        rel_parts = [p for p in target_raw.parts if p not in ("", ".")]

    cur = root_resolved
    limit = len(rel_parts) if check_final else max(0, len(rel_parts) - 1)
    for idx in range(limit):
        cur = cur / rel_parts[idx]
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            break
        except OSError:
            return True
        if stat.S_ISLNK(st.st_mode):
            return True

    candidate = root_resolved.joinpath(*rel_parts) if rel_parts else root_resolved
    try:
        if check_final:
            resolved = candidate.resolve(strict=False)
            resolved.relative_to(root_resolved)
            if os.path.lexists(candidate) and resolved != candidate:
                return True
        else:
            parent = candidate.parent
            if rel_parts:
                resolved_parent = parent.resolve(strict=False)
                resolved_parent.relative_to(root_resolved)
                if os.path.lexists(parent) and resolved_parent != parent:
                    return True
    except (OSError, ValueError):
        return True

    return False


def _open_regular_nofollow(path: Path) -> Optional[tuple[int, os.stat_result]]:
    """Open an existing regular non-symlink file with ``O_NOFOLLOW`` and ``O_NONBLOCK``."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return None
        return fd, st
    except OSError:
        os.close(fd)
        return None


def _path_allowed(path: Path, root: Optional[str | Path]) -> bool:
    if root is not None:
        return not has_symlink_component(root, path, check_final=True)
    return not has_any_symlink_ancestor(path, check_final=True)


# --------------------------------------------------------------------------- #
# Pure-Python binary / hash helpers
# --------------------------------------------------------------------------- #


def bytes_sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def file_sha256(path: Path, *, root: Optional[str | Path] = None) -> str:
    """Stream-hash a regular non-symlink file after ancestor symlink validation, returning ``""`` on error."""
    if not _path_allowed(path, root):
        return ""
    opened = _open_regular_nofollow(path)
    if opened is None:
        return ""
    fd, _st = opened
    digest = hashlib.sha256()
    try:
        with os.fdopen(fd, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def is_binary_extension(path: str | Path) -> bool:
    return Path(path).suffix.lower() in BINARY_EXTENSIONS


def is_binary_bytes(sample: bytes) -> bool:
    return b"\x00" in sample[:BINARY_PROBE_BYTES]


def is_binary_file(
    path: Path,
    *,
    size: Optional[int] = None,
    sample: Optional[bytes] = None,
    max_file_bytes: int = MAX_FILE_BYTES,
    root: Optional[str | Path] = None,
) -> tuple[bool, bool]:
    """Return ``(is_binary, too_large)`` without reading more than 8 KiB.

    Files exceeding ``max_file_bytes`` are marked both ``is_binary=True`` and
    ``too_large=True`` so callers skip text diffing while keeping honest metadata.
    """
    needs_disk_stat = size is None
    needs_disk_read = sample is None
    if (needs_disk_stat or needs_disk_read) and not _path_allowed(path, root):
        return False, False
    if size is None:
        try:
            st = path.lstat()
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                return False, False
            size = int(st.st_size)
        except OSError:
            return False, False
    if size > max_file_bytes:
        return True, True
    if is_binary_extension(path):
        return True, False
    if sample is None:
        opened = _open_regular_nofollow(path)
        if opened is None:
            return False, False
        fd, st = opened
        try:
            if st.st_size > max_file_bytes:
                os.close(fd)
                return True, True
            with os.fdopen(fd, "rb") as fh:
                sample = fh.read(BINARY_PROBE_BYTES)
        except OSError:
            return False, False
    if is_binary_bytes(sample):
        return True, False
    return False, False


def safe_read_bytes(
    path: Path,
    *,
    max_file_bytes: int = MAX_FILE_BYTES,
    root: Optional[str | Path] = None,
) -> tuple[Optional[bytes], str]:
    """Read a regular non-symlink file after full ancestor symlink validation if within ``max_file_bytes``."""
    if not _path_allowed(path, root):
        return None, "unavailable"
    opened = _open_regular_nofollow(path)
    if opened is None:
        try:
            st = path.lstat()
            if stat.S_ISLNK(st.st_mode):
                return None, "unavailable"
        except FileNotFoundError:
            return None, "missing"
        except OSError:
            return None, "unavailable"
        return None, "missing"
    fd, st = opened
    try:
        if st.st_size > max_file_bytes:
            os.close(fd)
            return None, "too_large"
        with os.fdopen(fd, "rb") as fh:
            data = fh.read(max_file_bytes + 1)
        if len(data) > max_file_bytes:
            return None, "too_large"
        return data, ""
    except OSError:
        return None, "unavailable"


# --------------------------------------------------------------------------- #
# Safe Git baseline helper (zero hooks / filters / textconv / external diff / RCE)
# --------------------------------------------------------------------------- #


def _is_stripped_git_env_key(key: str) -> bool:
    return key in _STRIPPED_GIT_ENV_KEYS or key.startswith(_STRIPPED_GIT_ENV_PREFIXES)


def build_safe_git_env(
    extra: Optional[dict[str, str]] = None,
    *,
    config_overrides: Optional[Iterable[tuple[str, str]]] = None,
) -> dict[str, str]:
    """Build a strictly isolated environment for subprocess Git invocations.

    Strips all inherited Git execution/config/repository-redirection variables
    (including ``GIT_CONFIG_KEY_*``, ``GIT_CONFIG_VALUE_*``, and ``GIT_INDEX_FILE``),
    preserves explicitly passed safe caller overrides such as temporary
    ``GIT_INDEX_FILE``, enforces ``SAFE_GIT_ENV``, and optionally injects dynamic
    config overrides via ``GIT_CONFIG_COUNT``/``GIT_CONFIG_KEY_i``/``GIT_CONFIG_VALUE_i``.
    """
    env = {k: v for k, v in os.environ.items() if not _is_stripped_git_env_key(k)}
    if extra:
        for k, v in extra.items():
            if k in _ALLOWED_EXTRA_GIT_ENV_KEYS or not _is_stripped_git_env_key(k):
                env[k] = v
    env.update(SAFE_GIT_ENV)
    if config_overrides:
        idx = 0
        for key, value in config_overrides:
            if not key or "\x00" in key or "\n" in key or "\r" in key or "\x00" in value:
                continue
            env[f"GIT_CONFIG_KEY_{idx}"] = key
            env[f"GIT_CONFIG_VALUE_{idx}"] = value
            idx += 1
        if idx > 0:
            env["GIT_CONFIG_COUNT"] = str(idx)
    return env


def _parse_scoped_null_config_keys(raw: bytes) -> list[str]:
    """Parse ``git config --show-scope --null --name-only`` output, excluding ``command`` scope."""
    if not raw:
        return []
    tokens = raw.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens.pop()
    keys: list[str] = []
    idx = 0
    while idx + 1 < len(tokens):
        scope = tokens[idx].decode("utf-8", errors="ignore").strip().lower()
        key_bytes = tokens[idx + 1]
        idx += 2
        if scope == "command":
            continue
        key = key_bytes.decode("utf-8", errors="surrogateescape")
        if key and "\x00" not in key and "\n" not in key and "\r" not in key:
            keys.append(key)
    return keys


def _parse_null_config_keys(raw: bytes) -> list[str]:
    """Parse ``git config --null --name-only`` output into canonical key names."""
    if not raw:
        return []
    keys: list[str] = []
    for token in raw.split(b"\x00"):
        if not token:
            continue
        key = token.decode("utf-8", errors="surrogateescape")
        if key and "\x00" not in key and "\n" not in key and "\r" not in key:
            keys.append(key)
    return keys


def _find_git_root_for_gitmodules(workspace: str | Path) -> tuple[Optional[Path], list[Path]]:
    """Locate the nearest repo working-tree root and any ``.git/modules`` directories via ``lstat``."""
    try:
        start = Path(workspace).expanduser().resolve(strict=False)
    except OSError:
        return None, []

    modules_dirs: list[Path] = []
    seen_modules: set[Path] = set()

    def _add_modules_dir(candidate: Path) -> None:
        try:
            st = os.lstat(candidate)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                return
            res = candidate.resolve(strict=False)
        except OSError:
            return
        if res not in seen_modules:
            seen_modules.add(res)
            modules_dirs.append(candidate)

    def _collect_commondir_modules(gitdir: Path) -> None:
        _add_modules_dir(gitdir / "modules")
        commondir_file = gitdir / "commondir"
        try:
            st = os.lstat(commondir_file)
            if not stat.S_ISREG(st.st_mode):
                return
            rel_common = commondir_file.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            return
        if rel_common and "\x00" not in rel_common:
            common_path = (
                Path(rel_common) if Path(rel_common).is_absolute() else (gitdir / rel_common)
            )
            _add_modules_dir(common_path / "modules")

    cur = start
    for _ in range(64):
        dot_git = cur / ".git"
        try:
            st = os.lstat(dot_git)
        except OSError:
            st = None
        if st is not None:
            if stat.S_ISLNK(st.st_mode):
                return cur, modules_dirs
            if stat.S_ISDIR(st.st_mode):
                _collect_commondir_modules(dot_git)
                return cur, modules_dirs
            if stat.S_ISREG(st.st_mode):
                try:
                    raw = dot_git.read_bytes()[:4096].decode("utf-8", errors="ignore")
                except OSError:
                    return cur, modules_dirs
                for line in raw.splitlines():
                    if line.lower().startswith("gitdir:"):
                        gitdir_str = line.split(":", 1)[1].strip()
                        if gitdir_str and "\x00" not in gitdir_str:
                            gitdir = (
                                Path(gitdir_str)
                                if Path(gitdir_str).is_absolute()
                                else (cur / gitdir_str)
                            )
                            _collect_commondir_modules(gitdir)
                        break
                return cur, modules_dirs
        try:
            if (cur / "HEAD").is_file() and (cur / "config").is_file() and (cur / "objects").is_dir():
                _add_modules_dir(cur / "modules")
                return None, modules_dirs
        except OSError:
            pass
        if cur.parent == cur:
            break
        cur = cur.parent

    return None, modules_dirs


def _probe_git_config_keys(
    target_dir: str | Path,
    *,
    timeout: float = 2.0,
) -> tuple[list[str], Optional[str]]:
    """Run Git's native read-only config parser to enumerate effective dangerous keys.

    Returns ``(keys, error)``. ``error`` is ``None`` on exit code ``0`` (matches found) or
    ``1`` (no matches / non-git directory). Any other exit code (e.g. ``128`` on syntax
    error, exceeded include depth > 10, missing directory) or timeout/OSError returns a
    non-empty ``error`` so callers fail closed.
    """
    probe_env = build_safe_git_env()
    probe_timeout = min(max(float(timeout), 0.1), 5.0)
    try:
        proc = subprocess.run(
            [
                "git",
                *_GIT_CONFIG_PROBE_FLAGS,
                "-C",
                str(target_dir),
                "config",
                "--includes",
                "--show-scope",
                "--null",
                "--name-only",
                "--get-regexp",
                _DANGEROUS_GIT_CONFIG_REGEX,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=False,
            env=probe_env,
            timeout=probe_timeout,
        )
    except subprocess.TimeoutExpired:
        return [], "git config safety probe timed out"
    except OSError as exc:
        return [], f"git config safety probe failed: {exc}"

    if proc.returncode not in (0, 1):
        detail = proc.stderr.decode("utf-8", errors="replace").strip()[:200]
        return [], detail or f"git config safety probe exited with code {proc.returncode}"

    keys = _parse_scoped_null_config_keys(proc.stdout) if proc.returncode == 0 else []
    return keys, None


def _parse_origin_null_includeif_entries(
    raw: bytes,
    *,
    with_scope: bool,
) -> tuple[list[tuple[str, str]], Optional[str]]:
    """Parse ``git config --show-origin --null --get-regexp '^includeif\\..*\\.path$'`` output.

    With ``--null``, Git separates scope/origin/key-value fields using NUL bytes (``\\x00``)
    and separates key from value within the last field using a single newline (``\\n``).
    """
    if not raw:
        return [], None
    tokens = raw.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens.pop()
    stride = 3 if with_scope else 2
    if len(tokens) % stride != 0:
        return [], "malformed git config includeIf probe output"

    entries: list[tuple[str, str]] = []
    idx = 0
    while idx < len(tokens):
        if with_scope:
            scope = tokens[idx].decode("utf-8", errors="ignore").strip().lower()
            origin_bytes = tokens[idx + 1]
            kv_bytes = tokens[idx + 2]
            idx += 3
            if scope == "command":
                continue
        else:
            origin_bytes = tokens[idx]
            kv_bytes = tokens[idx + 1]
            idx += 2

        origin = origin_bytes.decode("utf-8", errors="surrogateescape")
        if b"\n" not in kv_bytes:
            return [], "git includeIf directive is missing a path value"
        _, val_bytes = kv_bytes.split(b"\n", 1)
        val = val_bytes.decode("utf-8", errors="surrogateescape")
        entries.append((origin, val))
    return entries, None


def _resolve_origin_file(
    origin: str,
    target_dir: Path,
    repo_root: Optional[Path],
) -> tuple[Optional[Path], Optional[str]]:
    """Resolve a Git ``--show-origin`` ``file:<path>`` string to a concrete filesystem path."""
    if not origin.startswith("file:"):
        return None, f"unsupported git config includeIf origin: {origin[:80]}"
    raw_origin = origin[5:]
    if not raw_origin or "\x00" in raw_origin:
        return None, "invalid git config includeIf origin path"
    origin_path = Path(raw_origin)
    if origin_path.is_absolute():
        return origin_path, None
    if repo_root is not None:
        candidate = repo_root / origin_path
        if candidate.exists():
            return candidate, None
    fallback = target_dir / origin_path
    if fallback.exists():
        return fallback, None
    return (repo_root / origin_path) if repo_root is not None else fallback, None


def _resolve_includeif_target(
    origin_file: Path,
    raw_value: str,
) -> tuple[Optional[Path], Optional[str]]:
    """Resolve an ``includeIf.<cond>.path`` target per Git's config include path rules."""
    if not raw_value:
        return None, None
    if "\x00" in raw_value:
        return None, "git includeIf path contains NUL byte"
    if raw_value.startswith("~"):
        try:
            expanded = os.path.expanduser(raw_value)
        except (OSError, RuntimeError) as exc:
            return None, f"could not expand git includeIf path: {exc}"
        if not expanded or expanded.startswith("~"):
            return None, "could not expand git includeIf path"
        return Path(expanded), None
    if os.path.isabs(raw_value):
        return Path(raw_value), None
    return origin_file.parent / raw_value, None


def _is_devnull_path(path: Path) -> bool:
    try:
        return os.path.samefile(path, os.devnull)
    except OSError:
        return False


def _parse_origin_null_combined_entries(
    raw: bytes,
) -> tuple[list[str], list[tuple[str, str]], Optional[str]]:
    """Parse ``git config --file <path> --includes --show-origin --null --get-regexp`` output
    for the combined dangerous-key + ``includeif.*.path`` regex in a single subprocess pass.
    """
    if not raw:
        return [], [], None
    tokens = raw.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens.pop()
    if len(tokens) % 2 != 0:
        return [], [], "malformed git config includeIf probe output"

    dangerous_keys: list[str] = []
    includeif_entries: list[tuple[str, str]] = []
    idx = 0
    while idx < len(tokens):
        origin_bytes = tokens[idx]
        kv_bytes = tokens[idx + 1]
        idx += 2

        if b"\n" in kv_bytes:
            key_bytes, val_bytes = kv_bytes.split(b"\n", 1)
            has_val = True
        else:
            key_bytes, val_bytes = kv_bytes, b""
            has_val = False

        key = key_bytes.decode("utf-8", errors="surrogateescape")
        lower_key = key.lower()
        if lower_key.startswith("includeif.") and lower_key.endswith(".path"):
            if not has_val:
                return [], [], "git includeIf directive is missing a path value"
            origin = origin_bytes.decode("utf-8", errors="surrogateescape")
            val = val_bytes.decode("utf-8", errors="surrogateescape")
            includeif_entries.append((origin, val))
        elif key:
            dangerous_keys.append(key)
    return dangerous_keys, includeif_entries, None


def _probe_includeif_config_keys(
    target_dir: str | Path,
    *,
    timeout: float = 5.0,
    visited_files: Optional[set[tuple[Path, Path]]] = None,
) -> tuple[list[str], Optional[str]]:
    """Unconditionally traverse all ``[includeIf "<cond>"] path = ...`` targets and collect dangerous keys.

    Even when a condition (e.g. ``onbranch:task/``, ``gitdir:**/worktrees/**``,
    ``gitdir/i:**/worktrees/**``) is inactive during the probe, a subsequent Git command such as
    ``git worktree add`` may activate it. This probe enumerates every conditional include target
    recursively within bounded depth (<= 12) and file count (<= 64), skipping missing files per
    Git semantics and failing closed on syntax errors, limit overflow, non-regular targets,
    timeouts, or OS errors.
    """
    probe_env = build_safe_git_env()
    probe_timeout = min(max(float(timeout), 0.1), 10.0)
    deadline = time.monotonic() + probe_timeout
    seen: set[tuple[Path, Path]] = visited_files if visited_files is not None else set()

    try:
        target_path = Path(target_dir).expanduser().resolve(strict=False)
    except OSError as exc:
        return [], f"git includeIf safety probe failed: {exc}"
    repo_root, _modules = _find_git_root_for_gitmodules(target_dir)

    try:
        proc = subprocess.run(
            [
                "git",
                *_GIT_CONFIG_PROBE_FLAGS,
                "-C",
                str(target_dir),
                "config",
                "--includes",
                "--show-scope",
                "--show-origin",
                "--null",
                "--get-regexp",
                _INCLUDEIF_PATH_REGEX,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=False,
            env=probe_env,
            timeout=probe_timeout,
        )
    except subprocess.TimeoutExpired:
        return [], "git includeIf safety probe timed out"
    except OSError as exc:
        return [], f"git includeIf safety probe failed: {exc}"

    if proc.returncode not in (0, 1):
        detail = proc.stderr.decode("utf-8", errors="replace").strip()[:200]
        return [], detail or f"git includeIf safety probe exited with code {proc.returncode}"
    if proc.returncode == 1:
        return [], None

    root_entries, parse_err = _parse_origin_null_includeif_entries(proc.stdout, with_scope=True)
    if parse_err is not None:
        return [], parse_err

    queue: deque[tuple[Path, int]] = deque()
    for origin, raw_val in root_entries:
        origin_file, orig_err = _resolve_origin_file(origin, target_path, repo_root)
        if orig_err is not None or origin_file is None:
            return [], orig_err or "invalid git includeIf origin"
        target_file, target_err = _resolve_includeif_target(origin_file, raw_val)
        if target_err is not None:
            return [], target_err
        if target_file is not None:
            queue.append((target_file, 1))

    def _preflight_queue_limit() -> Optional[str]:
        if len(seen) + len(queue) <= _MAX_INCLUDEIF_FILES:
            return None
        pending_unique: set[tuple[Path, Path]] = set()
        for q_path, _q_depth in queue:
            try:
                q_st = os.stat(q_path)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as exc:
                return f"git includeIf safety probe cannot access target: {exc}"
            if not stat.S_ISREG(q_st.st_mode):
                if _is_devnull_path(q_path):
                    continue
                return "git includeIf safety probe refused non-regular include target"
            try:
                q_key = (q_path.resolve(strict=True), q_path.parent.resolve(strict=True))
            except OSError as exc:
                return f"git includeIf safety probe failed to resolve target: {exc}"
            if q_key not in seen:
                pending_unique.add(q_key)
                if len(seen) + len(pending_unique) > _MAX_INCLUDEIF_FILES:
                    return (
                        f"git includeIf safety probe exceeded maximum file limit "
                        f"({_MAX_INCLUDEIF_FILES})"
                    )
        return None

    limit_err = _preflight_queue_limit()
    if limit_err is not None:
        return [], limit_err

    keys: list[str] = []
    while queue:
        candidate_path, depth = queue.popleft()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return [], "git includeIf safety probe timed out"

        try:
            st = os.stat(candidate_path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            return [], f"git includeIf safety probe cannot access target: {exc}"

        if not stat.S_ISREG(st.st_mode):
            if _is_devnull_path(candidate_path):
                continue
            return [], "git includeIf safety probe refused non-regular include target"

        try:
            resolved_target = candidate_path.resolve(strict=True)
            resolved_parent = candidate_path.parent.resolve(strict=True)
        except OSError as exc:
            return [], f"git includeIf safety probe failed to resolve target: {exc}"

        dedup_key = (resolved_target, resolved_parent)
        if dedup_key in seen:
            continue
        if depth > _MAX_INCLUDEIF_DEPTH:
            return (
                [],
                f"git includeIf safety probe exceeded maximum depth ({_MAX_INCLUDEIF_DEPTH})",
            )
        if len(seen) >= _MAX_INCLUDEIF_FILES:
            return (
                [],
                f"git includeIf safety probe exceeded maximum file limit ({_MAX_INCLUDEIF_FILES})",
            )
        seen.add(dedup_key)
        logical_path = resolved_parent / candidate_path.name

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return [], "git includeIf safety probe timed out"
        try:
            combined_proc = subprocess.run(
                [
                    "git",
                    *_GIT_CONFIG_PROBE_FLAGS,
                    "config",
                    "--file",
                    str(logical_path),
                    "--includes",
                    "--show-origin",
                    "--null",
                    "--get-regexp",
                    _INCLUDEIF_FILE_COMBINED_REGEX,
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=False,
                env=probe_env,
                timeout=remaining,
            )
        except subprocess.TimeoutExpired:
            return [], "git includeIf safety probe timed out"
        except OSError as exc:
            return [], f"git includeIf safety probe failed: {exc}"

        if combined_proc.returncode not in (0, 1):
            detail = combined_proc.stderr.decode("utf-8", errors="replace").strip()[:200]
            return (
                [],
                detail or f"git includeIf safety probe exited with code {combined_proc.returncode}",
            )
        if combined_proc.returncode == 0:
            found_keys, nested_entries, parse_err = _parse_origin_null_combined_entries(
                combined_proc.stdout
            )
            if parse_err is not None:
                return [], parse_err
            keys.extend(found_keys)
            for nested_origin, nested_val in nested_entries:
                nested_origin_file, nested_orig_err = _resolve_origin_file(
                    nested_origin, logical_path.parent, repo_root
                )
                if nested_orig_err is not None or nested_origin_file is None:
                    return [], nested_orig_err or "invalid nested git includeIf origin"
                nested_target, nested_target_err = _resolve_includeif_target(
                    nested_origin_file, nested_val
                )
                if nested_target_err is not None:
                    return [], nested_target_err
                if nested_target is not None:
                    queue.append((nested_target, depth + 1))
            limit_err = _preflight_queue_limit()
            if limit_err is not None:
                return [], limit_err

    return keys, None


def _probe_gitmodules_keys(
    target_dir: str | Path,
    *,
    has_submodule_config_key: bool,
    timeout: float = 2.0,
) -> tuple[list[str], Optional[str]]:
    """Enumerate submodule names from ``.gitmodules`` (worktree, ``HEAD``, index) and ``.git/modules``.

    Defeats ``.gitmodules`` setting ``ignore = none`` to bypass ``-c diff.ignoreSubmodules=all``.
    """
    repo_root, modules_dirs = _find_git_root_for_gitmodules(target_dir)
    dot_gitmodules = (repo_root / ".gitmodules") if repo_root is not None else None
    dot_gitmodules_st: Optional[os.stat_result] = None
    if dot_gitmodules is not None:
        try:
            dot_gitmodules_st = os.lstat(dot_gitmodules)
        except OSError:
            dot_gitmodules_st = None

    if dot_gitmodules_st is None and not modules_dirs and not has_submodule_config_key:
        return [], None

    probe_env = build_safe_git_env()
    probe_timeout = min(max(float(timeout), 0.1), 5.0)
    keys: list[str] = []

    if (
        dot_gitmodules is not None
        and repo_root is not None
        and dot_gitmodules_st is not None
        and not stat.S_ISLNK(dot_gitmodules_st.st_mode)
        and stat.S_ISREG(dot_gitmodules_st.st_mode)
        and not has_symlink_component(repo_root, dot_gitmodules, check_final=True)
    ):
        try:
            proc = subprocess.run(
                [
                    "git",
                    *_GIT_CONFIG_PROBE_FLAGS,
                    "-C",
                    str(repo_root),
                    "config",
                    "--no-includes",
                    "--file",
                    str(dot_gitmodules),
                    "--null",
                    "--name-only",
                    "--get-regexp",
                    r"^submodule\.",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=False,
                env=probe_env,
                timeout=probe_timeout,
            )
        except subprocess.TimeoutExpired:
            return [], "gitmodules safety probe timed out"
        except OSError as exc:
            return [], f"gitmodules safety probe failed: {exc}"
        if proc.returncode not in (0, 1):
            detail = proc.stderr.decode("utf-8", errors="replace").strip()[:200]
            return [], detail or f"gitmodules safety probe exited with code {proc.returncode}"
        if proc.returncode == 0:
            keys.extend(_parse_null_config_keys(proc.stdout))

    # Also inspect committed and staged .gitmodules blobs so deleting .gitmodules in the
    # worktree cannot hide a submodule's ``ignore = none`` entry.
    for blob_spec in ("HEAD:.gitmodules", ":.gitmodules"):
        try:
            blob_proc = subprocess.run(
                [
                    "git",
                    *_GIT_CONFIG_PROBE_FLAGS,
                    "-C",
                    str(target_dir),
                    "config",
                    "--no-includes",
                    "--blob",
                    blob_spec,
                    "--null",
                    "--name-only",
                    "--get-regexp",
                    r"^submodule\.",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=False,
                env=probe_env,
                timeout=probe_timeout,
            )
        except (subprocess.TimeoutExpired, OSError):
            continue
        if blob_proc.returncode == 0:
            keys.extend(_parse_null_config_keys(blob_proc.stdout))

    # Belt-and-suspenders: enumerate submodule directories inside .git/modules/ without following symlinks.
    for mdir in modules_dirs:
        stack: list[tuple[Path, str, int]] = [(mdir, "", 0)]
        scanned_entries = 0
        while stack and scanned_entries < 256:
            cur_m, rel_prefix, depth = stack.pop()
            if depth > 4:
                continue
            try:
                with os.scandir(cur_m) as it:
                    for item in it:
                        scanned_entries += 1
                        if scanned_entries > 256:
                            break
                        try:
                            if item.is_symlink() or not item.is_dir(follow_symlinks=False):
                                continue
                        except OSError:
                            continue
                        sub_rel = f"{rel_prefix}/{item.name}" if rel_prefix else item.name
                        child_path = Path(item.path)
                        if (child_path / "config").is_file():
                            keys.append(f"submodule.{sub_rel}.ignore")
                        else:
                            stack.append((child_path, sub_rel, depth + 1))
            except OSError:
                continue

    return keys, None


def _overrides_from_git_config_keys(keys: Iterable[str]) -> list[tuple[str, str]]:
    """Map enumerated Git config key names into safe neutralizing ``(key, value)`` pairs."""
    overrides: dict[str, str] = {}

    def _set(k: str, v: str) -> None:
        if k and "\x00" not in k and "\n" not in k and "\r" not in k and "\x00" not in v:
            overrides[k] = v

    for raw_key in keys:
        first_dot = raw_key.find(".")
        if first_dot <= 0 or first_dot == len(raw_key) - 1:
            continue
        last_dot = raw_key.rfind(".")
        section = raw_key[:first_dot].lower()
        var = raw_key[last_dot + 1 :].lower()
        subsection: Optional[str] = (
            raw_key[first_dot + 1 : last_dot] if last_dot > first_dot else None
        )

        if section == "filter":
            if subsection is not None:
                _set(f"filter.{subsection}.clean", "")
                _set(f"filter.{subsection}.smudge", "")
                _set(f"filter.{subsection}.process", "")
                _set(f"filter.{subsection}.required", "false")
        elif section == "diff":
            if subsection is not None:
                _set(f"diff.{subsection}.textconv", "")
                _set(f"diff.{subsection}.command", "")
                _set(f"diff.{subsection}.cachetextconv", "false")
            elif var == "external":
                _set("diff.external", "")
            elif var == "ignoresubmodules":
                _set("diff.ignoreSubmodules", "all")
            elif var in ("tool", "guitool"):
                _set(f"diff.{var}", "")
        elif section == "merge":
            if subsection is not None:
                _set(f"merge.{subsection}.driver", "")
            elif var in ("tool", "guitool"):
                _set(f"merge.{var}", "")
        elif section == "gpg":
            if subsection is not None:
                _set(f"gpg.{subsection}.program", "false")
                _set(f"gpg.{subsection}.defaultKeyCommand", "")
            elif var == "program":
                _set("gpg.program", "false")
        elif section == "credential":
            if subsection is not None:
                _set(f"credential.{subsection}.helper", "")
                _set(f"credential.{subsection}.askPass", "true")
            elif var == "helper":
                _set("credential.helper", "")
            elif var == "askpass":
                _set("credential.askPass", "true")
        elif section in ("difftool", "mergetool"):
            if subsection is not None:
                _set(f"{section}.{subsection}.cmd", "")
                if var == "path":
                    _set(f"{section}.{subsection}.path", "false")
            elif var == "cmd":
                _set(f"{section}.cmd", "")
        elif section == "pager":
            if subsection is None and var:
                _set(f"pager.{var}", "false")
        elif section == "protocol":
            if subsection is not None:
                _set(
                    f"protocol.{subsection}.allow",
                    "user" if subsection == "file" else "never",
                )
            elif var == "allow":
                _set("protocol.allow", "never")
        elif section == "submodule":
            if subsection is not None:
                _set(f"submodule.{subsection}.ignore", "all")
                _set(f"submodule.{subsection}.active", "false")
                _set(f"submodule.{subsection}.update", "none")
            elif var == "recurse":
                _set("submodule.recurse", "false")
        elif section == "core" and subsection is None:
            if var == "hookspath":
                _set("core.hooksPath", "/dev/null")
            elif var == "fsmonitor":
                _set("core.fsmonitor", "false")
            elif var == "pager":
                _set("core.pager", "cat")
            elif var == "sshcommand":
                _set("core.sshCommand", "false")
            elif var == "editor":
                _set("core.editor", "false")
            elif var == "sequenceeditor":
                _set("core.sequenceEditor", "false")
            elif var == "attributesfile":
                _set("core.attributesFile", "/dev/null")
            elif var == "askpass":
                _set("core.askPass", "true")
            elif var == "alternaterefscommand":
                _set("core.alternateRefsCommand", "")
            elif var == "gitproxy":
                _set("core.gitProxy", "")
            elif var == "unsetenv":
                _set("core.unsetenv", "")
        elif section == "sequence" and subsection is None and var == "editor":
            _set("sequence.editor", "false")
        elif section in ("commit", "tag", "push") and subsection is None and var == "gpgsign":
            _set(f"{section}.gpgSign", "false")
        elif section == "alias" and subsection is None and var:
            _set(f"alias.{var}", "")
        elif section == "remote" and subsection is not None:
            if var in ("uploadpack", "receivepack"):
                _set(f"remote.{subsection}.{var}", "false")
            elif var == "proxy":
                _set(f"remote.{subsection}.proxy", "")
        elif section == "uploadpack" and subsection is None and var == "packobjectshook":
            _set("uploadpack.packObjectsHook", "")
        elif section == "sendemail" and subsection is None and var == "sendmailcmd":
            _set("sendemail.sendmailCmd", "false")

    return sorted(overrides.items(), key=lambda pair: pair[0])


def dynamic_git_safety_overrides(
    workspace: str | Path,
    *,
    timeout: float = 2.0,
    extra_config_dirs: Iterable[str | Path] = (),
) -> tuple[list[tuple[str, str]], Optional[str]]:
    """Enumerate dangerous effective Git config keys via Git's native read-only parser.

    Uses ``git --no-pager --no-replace-objects ... config --includes --show-scope
    --null --name-only --get-regexp ...`` (zero command execution), unconditional recursive
    ``[includeIf "<cond>"]`` target enumeration (bounded by depth <= 12, files <= 64, fail-closed
    on syntax error/overflow/timeout/OSError), and ``.gitmodules`` inspection so subsection names
    containing ``=``, UTF-8 BOM, same-line dual headers, deep ``[include]`` chains up to Git's
    limit (10), >32 include files, >1 MiB padding, backslash continuations, inline-quoted ``#``
    paths, conditional ``[includeIf]`` branches/gitdirs, ``config.worktree``, and submodules are
    all neutralized identically to Git itself.

    Returns ``(overrides, error)``; callers must fail closed when ``error`` is not ``None``.
    """
    dirs_to_scan: list[str | Path] = [workspace]
    seen_dirs: set[str] = set()
    try:
        seen_dirs.add(str(Path(workspace).expanduser().resolve(strict=False)))
    except OSError:
        seen_dirs.add(str(workspace))

    for extra_dir in extra_config_dirs:
        if not extra_dir:
            continue
        try:
            extra_path = Path(extra_dir).expanduser()
            if not extra_path.is_dir():
                continue
            key_str = str(extra_path.resolve(strict=False))
        except OSError:
            continue
        if key_str not in seen_dirs:
            seen_dirs.add(key_str)
            dirs_to_scan.append(extra_path)

    collected_keys: list[str] = []
    visited_includeif_files: set[tuple[Path, Path]] = set()
    for target_dir in dirs_to_scan:
        cfg_keys, cfg_err = _probe_git_config_keys(target_dir, timeout=timeout)
        if cfg_err is not None:
            return [], cfg_err
        collected_keys.extend(cfg_keys)

        inc_keys, inc_err = _probe_includeif_config_keys(
            target_dir,
            timeout=max(float(timeout), 5.0),
            visited_files=visited_includeif_files,
        )
        if inc_err is not None:
            return [], inc_err
        collected_keys.extend(inc_keys)

        has_sub_key = any(
            k.lower().startswith("submodule.") for k in (*cfg_keys, *inc_keys)
        )
        sub_keys, sub_err = _probe_gitmodules_keys(
            target_dir,
            has_submodule_config_key=has_sub_key,
            timeout=timeout,
        )
        if sub_err is not None:
            return [], sub_err
        collected_keys.extend(sub_keys)

    return _overrides_from_git_config_keys(collected_keys), None


def dynamic_git_safety_flags(workspace: str | Path, *, timeout: float = 2.0) -> list[str]:
    """Return ``-c key=value`` flags for callers inspecting dynamic safety overrides.

    Note: ``safe_git()`` injects all overrides via ``GIT_CONFIG_COUNT`` /
    ``GIT_CONFIG_KEY_i`` / ``GIT_CONFIG_VALUE_i`` instead of ``-c`` so subsection names
    containing ``=`` are always neutralized without first-``=`` ambiguity.
    """
    overrides, _err = dynamic_git_safety_overrides(workspace, timeout=timeout)
    flags: list[str] = []
    for key, value in overrides:
        if "=" in key:
            continue
        flags.extend(("-c", f"{key}={value}"))
    return flags


def _clean_rel_posix(rel_path: str) -> str:
    raw = str(rel_path or "").replace("\\", "/").strip()
    while raw.startswith("./"):
        raw = raw[2:]
    if not raw or raw.startswith("/") or raw.startswith("-") or "\x00" in raw:
        return ""
    parts = [p for p in raw.split("/") if p]
    if any(p in {".", ".."} for p in parts):
        return ""
    return "/".join(parts)


_DIFF_LIKE_SUBCOMMANDS: frozenset[str] = frozenset(
    {"diff", "diff-files", "diff-index", "diff-tree", "show", "log"}
)


def _harden_git_subcommand_args(args: tuple[str, ...]) -> list[str]:
    """Inject non-overridable CLI safety flags for diff/status subcommands."""
    if not args:
        return []
    subcmd = args[0]
    rest = list(args[1:])
    try:
        dash_idx = rest.index("--")
    except ValueError:
        dash_idx = len(rest)
    pre_opts = rest[:dash_idx]

    injected: list[str] = []
    if subcmd in _DIFF_LIKE_SUBCOMMANDS:
        if "--no-ext-diff" not in pre_opts:
            injected.append("--no-ext-diff")
        if "--no-textconv" not in pre_opts:
            injected.append("--no-textconv")
        if subcmd in ("diff", "diff-files", "diff-index", "diff-tree") and not any(
            opt == "--ignore-submodules" or opt.startswith("--ignore-submodules=")
            for opt in pre_opts
        ):
            injected.append("--ignore-submodules=all")
    elif subcmd == "status":
        if not any(
            opt == "--ignore-submodules" or opt.startswith("--ignore-submodules=")
            for opt in pre_opts
        ):
            injected.append("--ignore-submodules=all")

    return [subcmd, *injected, *rest]


def safe_git(
    workspace: str | Path,
    *args: str,
    timeout: float = 2.0,
    text: bool = False,
    env: Optional[dict[str, str]] = None,
    extra_config_dirs: Iterable[str | Path] = (),
) -> subprocess.CompletedProcess:
    """Run Git with isolated env, static safety flags, and ``GIT_CONFIG_COUNT`` overrides."""
    overrides, probe_err = dynamic_git_safety_overrides(
        workspace,
        timeout=timeout,
        extra_config_dirs=extra_config_dirs,
    )
    if probe_err is not None:
        err_msg = f"git safety probe refused execution (fail-closed): {probe_err}"
        return subprocess.CompletedProcess(
            args=["git", "-C", str(workspace), *args],
            returncode=128,
            stdout="" if text else b"",
            stderr=err_msg if text else err_msg.encode("utf-8", errors="replace"),
        )
    hardened_args = _harden_git_subcommand_args(args)
    return subprocess.run(
        ["git", *SAFE_GIT_FLAGS, "-C", str(workspace), *hardened_args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=text,
        env=build_safe_git_env(env, config_overrides=overrides),
        timeout=timeout,
    )


def _git_toplevel(workspace: Path, *, timeout: float = 2.0) -> Optional[Path]:
    try:
        proc = safe_git(workspace, "rev-parse", "--show-toplevel", timeout=timeout, text=True)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    top = (proc.stdout or "").strip()
    if not top:
        return None
    try:
        return Path(top).expanduser().resolve()
    except OSError:
        return None


def read_git_head_bytes(
    workspace: str | Path,
    rel_path: str,
    *,
    max_file_bytes: int = MAX_FILE_BYTES,
    timeout: float = 2.0,
) -> tuple[Optional[bytes], str]:
    """Read ``HEAD:<rel_path>`` via filter-safe ``git cat-file`` (never runs smudge/textconv).

    Enforces per-segment symlink checks and strict ``ws_root`` containment before mapping to
    ``git_top``, preventing symlink escapes into a parent repository.

    Returns ``(bytes, "git_head")`` on success, or ``(None, reason)`` where ``reason`` is
    ``"too_large"`` or ``"baseline_unavailable"``.
    """
    clean_rel = _clean_rel_posix(rel_path)
    if not clean_rel:
        return None, "baseline_unavailable"
    try:
        ws_root = Path(workspace).expanduser().resolve()
    except OSError:
        return None, "baseline_unavailable"

    raw_candidate = ws_root / clean_rel
    if has_symlink_component(ws_root, raw_candidate, check_final=True):
        return None, "baseline_unavailable"
    try:
        full_candidate = raw_candidate.resolve(strict=False)
        full_candidate.relative_to(ws_root)
    except (OSError, ValueError):
        return None, "baseline_unavailable"

    git_top = _git_toplevel(ws_root, timeout=timeout)
    if git_top is None:
        return None, "baseline_unavailable"

    # Resolve path strictly within ws_root first, then compute relative path to git toplevel.
    try:
        ws_rel_to_top = ws_root.relative_to(git_top)
        full_candidate.relative_to(git_top)
        git_rel = (ws_rel_to_top / clean_rel).as_posix()
    except ValueError:
        return None, "baseline_unavailable"
    git_rel = _clean_rel_posix(git_rel)
    if not git_rel:
        return None, "baseline_unavailable"

    obj_spec = f"HEAD:{git_rel}"
    try:
        size_proc = safe_git(git_top, "cat-file", "-s", obj_spec, timeout=timeout, text=True)
    except (OSError, subprocess.SubprocessError):
        return None, "baseline_unavailable"
    if size_proc.returncode != 0:
        return None, "baseline_unavailable"
    try:
        blob_size = int((size_proc.stdout or "").strip())
    except ValueError:
        return None, "baseline_unavailable"
    if blob_size > max_file_bytes:
        return None, "too_large"

    try:
        blob_proc = safe_git(git_top, "cat-file", "-p", obj_spec, timeout=timeout, text=False)
    except (OSError, subprocess.SubprocessError):
        return None, "baseline_unavailable"
    if blob_proc.returncode != 0:
        return None, "baseline_unavailable"
    return blob_proc.stdout, "git_head"


# --------------------------------------------------------------------------- #
# Data models
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class FileStatEntry:
    rel_path: str
    abs_path: str
    size: int
    mtime_ns: int
    ino: int
    is_binary_hint: bool = False


@dataclass
class ShellBaselineEntry:
    rel_path: str
    abs_path: str
    existed: bool
    size: int
    sha256: str
    is_binary: bool
    too_large: bool = False
    content_bytes: Optional[bytes] = None
    source: str = "memory_cache"
    baseline_available: bool = True


@dataclass
class PreTurnWorkspaceState:
    workspace: str
    captured_at: float
    pre_turn_message_count: int = 0
    files: dict[str, FileStatEntry] = field(default_factory=dict)
    total_files: int = 0
    total_bytes: int = 0
    scan_ms: float = 0.0
    truncated: bool = False
    truncation_reason: str = ""
    shell_baseline_captured: bool = False
    shell_baseline_mode: str = ""
    shell_baselines: dict[str, ShellBaselineEntry] = field(default_factory=dict)
    shell_baseline_unavailable_paths: set[str] = field(default_factory=set)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "workspace": self.workspace,
            "captured_at": self.captured_at,
            "pre_turn_message_count": self.pre_turn_message_count,
            "total_files": self.total_files,
            "total_bytes": self.total_bytes,
            "scan_ms": round(self.scan_ms, 2),
            "truncated": self.truncated,
            "truncation_reason": self.truncation_reason,
            "shell_baseline_captured": self.shell_baseline_captured,
            "shell_baseline_mode": self.shell_baseline_mode,
        }


@dataclass
class WorkspaceFileChange:
    path: str
    rel_path: str
    status: str  # "added" | "modified" | "deleted"
    is_binary: bool
    too_large: bool
    before_exists: bool
    after_exists: bool
    before_bytes: int
    after_bytes: int
    before_sha256: str
    after_sha256: str
    baseline_available: bool
    baseline_source: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "rel_path": self.rel_path,
            "status": self.status,
            "is_binary": self.is_binary,
            "too_large": self.too_large,
            "before_exists": self.before_exists,
            "after_exists": self.after_exists,
            "before_bytes": self.before_bytes,
            "after_bytes": self.after_bytes,
            "before_sha256": self.before_sha256,
            "after_sha256": self.after_sha256,
            "baseline_available": self.baseline_available,
            "baseline_source": self.baseline_source,
        }


@dataclass
class PostTurnWorkspaceDiff:
    workspace: str
    added: list[WorkspaceFileChange] = field(default_factory=list)
    modified: list[WorkspaceFileChange] = field(default_factory=list)
    deleted: list[WorkspaceFileChange] = field(default_factory=list)
    truncated: bool = False
    truncation_reason: str = ""
    scan_ms: float = 0.0
    total_files: int = 0
    pre_turn_message_count: int = 0
    shell_baseline_mode: str = ""

    @property
    def has_changes(self) -> bool:
        return bool(self.added or self.modified or self.deleted)

    def all_changes(self) -> list[WorkspaceFileChange]:
        return [*self.added, *self.modified, *self.deleted]

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace": self.workspace,
            "added": [c.to_dict() for c in self.added],
            "modified": [c.to_dict() for c in self.modified],
            "deleted": [c.to_dict() for c in self.deleted],
            "truncated": self.truncated,
            "truncation_reason": self.truncation_reason,
            "scan_ms": round(self.scan_ms, 2),
            "total_files": self.total_files,
            "pre_turn_message_count": self.pre_turn_message_count,
            "shell_baseline_mode": self.shell_baseline_mode,
        }


# --------------------------------------------------------------------------- #
# Bounded single-pass os.scandir scanner
# --------------------------------------------------------------------------- #


def _scan_workspace(
    root: Path,
    *,
    max_files: int = MAX_FILES,
    max_scan_ms: int = MAX_SCAN_MS,
) -> tuple[dict[str, FileStatEntry], int, float, bool, str]:
    """Single-pass iterative ``os.scandir`` with pre-descent pruning and hard bounds."""
    started = time.monotonic()
    entries: dict[str, FileStatEntry] = {}
    total_bytes = 0
    truncated = False
    truncation_reason = ""

    if not root.is_dir():
        return entries, 0, 0.0, False, ""

    bound_files = max(1, int(max_files))
    bound_ms = max(1, int(max_scan_ms))
    root_str = str(root)
    stack: list[tuple[str, str]] = [(root_str, "")]
    visited_count = 0

    while stack:
        elapsed_ms = (time.monotonic() - started) * 1000.0
        if elapsed_ms >= bound_ms:
            truncated = True
            truncation_reason = "max_scan_ms"
            break

        cur_dir, rel_prefix = stack.pop()
        try:
            scanner = os.scandir(cur_dir)
        except OSError:
            continue

        with scanner:
            for item in scanner:
                visited_count += 1
                if visited_count % _TIME_CHECK_INTERVAL == 0:
                    if (time.monotonic() - started) * 1000.0 >= bound_ms:
                        truncated = True
                        truncation_reason = "max_scan_ms"
                        break
                try:
                    if item.is_symlink():
                        continue
                    if item.is_dir(follow_symlinks=False):
                        if item.name in PRUNED_DIR_NAMES:
                            continue
                        next_rel = f"{rel_prefix}/{item.name}" if rel_prefix else item.name
                        stack.append((item.path, next_rel))
                        continue
                    if not item.is_file(follow_symlinks=False):
                        continue
                    st = item.stat(follow_symlinks=False)
                except OSError:
                    continue

                if len(entries) >= bound_files:
                    truncated = True
                    truncation_reason = "max_files"
                    break

                rel_posix = f"{rel_prefix}/{item.name}" if rel_prefix else item.name
                size = int(st.st_size)
                entries[rel_posix] = FileStatEntry(
                    rel_path=rel_posix,
                    abs_path=item.path,
                    size=size,
                    mtime_ns=int(st.st_mtime_ns),
                    ino=int(st.st_ino),
                    is_binary_hint=(size > MAX_FILE_BYTES or is_binary_extension(item.name)),
                )
                total_bytes += size

        if truncated:
            break

    scan_ms = (time.monotonic() - started) * 1000.0
    return entries, total_bytes, scan_ms, truncated, truncation_reason


# --------------------------------------------------------------------------- #
# Turn lifecycle interface (delegated by TurnEngine)
# --------------------------------------------------------------------------- #


def _validate_pre_turn_message_count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("pre_turn_message_count must be a non-negative integer")
    return value


def capture_pre_turn(
    workspace: str | Path,
    *,
    pre_turn_message_count: int = 0,
    max_files: int = MAX_FILES,
    max_scan_ms: int = MAX_SCAN_MS,
) -> PreTurnWorkspaceState:
    """Capture a lightweight bounded stat inventory before a turn executes."""
    clean_count = _validate_pre_turn_message_count(pre_turn_message_count)
    now = time.time()
    try:
        root = Path(workspace).expanduser().resolve()
    except OSError:
        return PreTurnWorkspaceState(
            workspace=str(workspace),
            captured_at=now,
            pre_turn_message_count=clean_count,
        )
    files, total_bytes, scan_ms, truncated, reason = _scan_workspace(
        root, max_files=max_files, max_scan_ms=max_scan_ms
    )
    return PreTurnWorkspaceState(
        workspace=str(root),
        captured_at=now,
        pre_turn_message_count=clean_count,
        files=files,
        total_files=len(files),
        total_bytes=total_bytes,
        scan_ms=scan_ms,
        truncated=truncated,
        truncation_reason=reason,
    )


def _rel_inside_workspace(root: Path, candidate: str | Path) -> Optional[tuple[str, Path]]:
    try:
        root_resolved = Path(root).expanduser().resolve()
        if has_symlink_component(root_resolved, candidate, check_final=True):
            return None
        raw_path = Path(candidate).expanduser()
        if ".." in raw_path.parts or "\x00" in str(candidate):
            return None
        resolved = (
            raw_path.resolve(strict=False)
            if raw_path.is_absolute()
            else (root_resolved / raw_path).resolve(strict=False)
        )
        rel = resolved.relative_to(root_resolved).as_posix()
    except (OSError, ValueError):
        return None
    if not rel or rel == ".":
        return None
    # Skip entries inside any pruned directory segment (not only top-level).
    parts = [p for p in rel.split("/") if p]
    if any(part in PRUNED_DIR_NAMES for part in parts):
        return None
    return rel, resolved


def capture_shell_baseline(
    workspace: str | Path,
    candidate_paths: Optional[Iterable[str | Path]] = None,
    *,
    pre_state: Optional[PreTurnWorkspaceState] = None,
    recovery: Optional[Any] = None,
    max_cache_files: int = SMALL_WORKSPACE_MAX_FILES,
    max_cache_bytes: int = SMALL_WORKSPACE_MAX_BYTES,
    max_file_bytes: int = MAX_FILE_BYTES,
) -> dict[str, Any]:
    """Capture pre-shell baselines before ``run_shell`` executes.

    Strategy (three-tier, fail-safe):
    1. Any explicit existing ``candidate_paths`` inside ``workspace`` are immediately
       snapshotted into ``recovery`` (if provided) and cached in ``pre_state``.
    2. For small workspaces (``<= 2,000`` files and ``<= 32 MiB``, not truncated),
       lazily cache pre-change bytes/SHA once per turn so opaque scripts
       (Python/sed/awk/shell loops) still have exact reversible baselines.
    3. For larger or truncated workspaces, fall back to filter-safe ``git cat-file``
       (if the workspace is a Git repository) or honestly mark
       ``baseline_unavailable``.
    """
    if pre_state is None:
        pre_state = capture_pre_turn(workspace)
    root = Path(pre_state.workspace).expanduser().resolve()

    snapshotted_candidates: list[str] = []
    cached_candidates = 0
    for raw_candidate in candidate_paths or ():
        located = _rel_inside_workspace(root, raw_candidate)
        if located is None:
            continue
        rel, abs_path = located
        if has_symlink_component(root, abs_path, check_final=True):
            continue
        if abs_path.is_symlink() or not abs_path.is_file():
            continue
        if recovery is not None and hasattr(recovery, "snapshot"):
            try:
                rec = recovery.snapshot(abs_path, reason="pre-modification", source="run_shell")
                if rec is not None:
                    snapshotted_candidates.append(str(abs_path))
            except Exception:  # noqa: BLE001 — never break tool execution
                pass
        if rel not in pre_state.shell_baselines:
            raw_bytes, _err = safe_read_bytes(abs_path, max_file_bytes=max_file_bytes, root=root)
            if has_symlink_component(root, abs_path, check_final=True):
                continue
            try:
                st = abs_path.lstat()
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    continue
                size = int(st.st_size)
            except OSError:
                continue
            is_bin, too_large = is_binary_file(
                abs_path, size=size, sample=raw_bytes, max_file_bytes=max_file_bytes, root=root
            )
            sha = (
                bytes_sha256(raw_bytes)
                if raw_bytes is not None
                else file_sha256(abs_path, root=root)
            )
            pre_state.shell_baselines[rel] = ShellBaselineEntry(
                rel_path=rel,
                abs_path=str(abs_path),
                existed=True,
                size=int(size),
                sha256=sha,
                is_binary=is_bin,
                too_large=too_large,
                content_bytes=raw_bytes if not too_large else None,
                source="recovery_snapshot" if str(abs_path) in snapshotted_candidates else "memory_cache",
                baseline_available=True,
            )
            cached_candidates += 1

    cached_files = cached_candidates
    cached_bytes = sum(
        len(entry.content_bytes)
        for entry in pre_state.shell_baselines.values()
        if entry.content_bytes is not None
    )

    if not pre_state.shell_baseline_captured:
        small_enough = (
            not pre_state.truncated
            and pre_state.total_files <= int(max_cache_files)
            and pre_state.total_bytes <= int(max_cache_bytes)
        )
        if small_enough:
            pre_state.shell_baseline_mode = "small_workspace_cache"
            for rel, stat_entry in pre_state.files.items():
                if rel in pre_state.shell_baselines:
                    continue
                abs_path = Path(stat_entry.abs_path)
                if has_symlink_component(root, abs_path, check_final=True):
                    continue
                if abs_path.is_symlink() or not abs_path.is_file():
                    continue
                if stat_entry.size > max_file_bytes:
                    pre_state.shell_baselines[rel] = ShellBaselineEntry(
                        rel_path=rel,
                        abs_path=stat_entry.abs_path,
                        existed=True,
                        size=stat_entry.size,
                        sha256=file_sha256(abs_path, root=root),
                        is_binary=True,
                        too_large=True,
                        content_bytes=None,
                        source="memory_cache",
                        baseline_available=False,
                    )
                    continue
                if cached_bytes + stat_entry.size > int(max_cache_bytes):
                    pre_state.shell_baseline_unavailable_paths.add(rel)
                    continue
                raw_bytes, _err = safe_read_bytes(abs_path, max_file_bytes=max_file_bytes, root=root)
                if raw_bytes is None:
                    pre_state.shell_baseline_unavailable_paths.add(rel)
                    continue
                is_bin, too_large = is_binary_file(
                    abs_path, size=len(raw_bytes), sample=raw_bytes, max_file_bytes=max_file_bytes, root=root
                )
                pre_state.shell_baselines[rel] = ShellBaselineEntry(
                    rel_path=rel,
                    abs_path=stat_entry.abs_path,
                    existed=True,
                    size=len(raw_bytes),
                    sha256=bytes_sha256(raw_bytes),
                    is_binary=is_bin,
                    too_large=too_large,
                    content_bytes=raw_bytes,
                    source="memory_cache",
                    baseline_available=True,
                )
                cached_bytes += len(raw_bytes)
                cached_files += 1
        elif _git_toplevel(root) is not None:
            pre_state.shell_baseline_mode = "git_head"
        else:
            pre_state.shell_baseline_mode = "baseline_unavailable"
        pre_state.shell_baseline_captured = True

    return {
        "ok": True,
        "mode": pre_state.shell_baseline_mode,
        "cached_files": cached_files,
        "cached_bytes": cached_bytes,
        "snapshotted_candidates": snapshotted_candidates,
        "baseline_unavailable": pre_state.shell_baseline_mode == "baseline_unavailable",
        "pre_state": pre_state,
    }


def diff_post_turn(
    pre_state: PreTurnWorkspaceState,
    workspace: Optional[str | Path] = None,
    *,
    recovery: Optional[Any] = None,
    max_files: int = MAX_FILES,
    max_scan_ms: int = MAX_SCAN_MS,
    max_file_bytes: int = MAX_FILE_BYTES,
) -> PostTurnWorkspaceDiff:
    """Diff post-turn workspace disk state against ``pre_state``.

    Produces complete ``added``, ``modified``, and ``deleted`` lists covering all
    file tools, ``office_document``, and ``run_shell``. When ``recovery`` is passed:
    - newly added files are recorded via ``recovery.record_created_file(...)``;
    - modified/deleted files that lack a pre-tool snapshot but have verified exact
      pre-turn bytes in ``pre_state.shell_baselines`` (``memory_cache``) are
      materialized into ``recovery.snapshot_bytes(...)`` so checkpoints can diff
      and atomically rewind opaque shell edits as well.
    """
    try:
        root = Path(workspace).expanduser().resolve() if workspace else Path(pre_state.workspace).expanduser().resolve()
    except OSError:
        root = Path(pre_state.workspace)

    post_files, _post_bytes, scan_ms, post_truncated, post_reason = _scan_workspace(
        root, max_files=max_files, max_scan_ms=max_scan_ms
    )

    seen_snapshots: set[str] = set()
    if recovery is not None:
        raw_seen = getattr(recovery, "_seen", None)
        if isinstance(raw_seen, set):
            seen_snapshots = set(raw_seen)

    added: list[WorkspaceFileChange] = []
    modified: list[WorkspaceFileChange] = []
    deleted: list[WorkspaceFileChange] = []

    # 1. Added & Modified
    for rel in sorted(post_files):
        post_entry = post_files[rel]
        pre_entry = pre_state.files.get(rel)
        abs_path = Path(post_entry.abs_path)
        if has_symlink_component(root, abs_path, check_final=True):
            continue

        if pre_entry is None:
            # If pre_state was truncated, a file missing from pre_state might have existed
            # prior to the turn; only treat as added when pre_state wasn't truncated, OR
            # when explicitly recorded/created (keep honest truncated flag on result).
            if pre_state.truncated and str(abs_path) in seen_snapshots:
                continue
            is_bin, too_large = is_binary_file(
                abs_path, size=post_entry.size, max_file_bytes=max_file_bytes, root=root
            )
            after_sha = file_sha256(abs_path, root=root)
            change = WorkspaceFileChange(
                path=post_entry.abs_path,
                rel_path=rel,
                status="added",
                is_binary=is_bin,
                too_large=too_large,
                before_exists=False,
                after_exists=True,
                before_bytes=0,
                after_bytes=post_entry.size,
                before_sha256="",
                after_sha256=after_sha,
                baseline_available=True,
                baseline_source="created_empty",
            )
            added.append(change)
            if recovery is not None and hasattr(recovery, "record_created_file") and not pre_state.truncated:
                try:
                    recovery.record_created_file(
                        abs_path, source="workspace_snapshot", reason="created-in-turn"
                    )
                except Exception:  # noqa: BLE001
                    pass
            continue

        # Existing before & after: detect change via (size, mtime_ns, ino).
        if (
            post_entry.size == pre_entry.size
            and post_entry.mtime_ns == pre_entry.mtime_ns
            and post_entry.ino == pre_entry.ino
        ):
            continue

        after_sha = file_sha256(abs_path, root=root)
        baseline = pre_state.shell_baselines.get(rel)
        if baseline is not None and baseline.sha256 and after_sha and baseline.sha256 == after_sha:
            # Content identical (e.g. `touch` or no-op rewrite).
            continue

        is_bin, too_large = is_binary_file(
            abs_path, size=post_entry.size, max_file_bytes=max_file_bytes, root=root
        )
        before_sha = baseline.sha256 if baseline is not None else ""
        before_bytes = pre_entry.size
        already_snapshotted = post_entry.abs_path in seen_snapshots

        if already_snapshotted:
            baseline_available = True
            baseline_source = "recovery_snapshot"
        elif baseline is not None and baseline.source == "memory_cache" and baseline.content_bytes is not None:
            baseline_available = True
            baseline_source = "memory_cache"
            if recovery is not None and hasattr(recovery, "snapshot_bytes"):
                try:
                    rec = recovery.snapshot_bytes(
                        abs_path,
                        baseline.content_bytes,
                        reason="pre-modification",
                        source="run_shell",
                    )
                    if rec is not None:
                        baseline_source = "recovery_snapshot"
                except Exception:  # noqa: BLE001
                    pass
        elif pre_state.shell_baseline_mode == "git_head":
            git_bytes, git_reason = read_git_head_bytes(root, rel, max_file_bytes=max_file_bytes)
            if git_bytes is not None:
                baseline_available = True
                baseline_source = "git_head"
                before_sha = bytes_sha256(git_bytes)
                if not is_bin and is_binary_bytes(git_bytes):
                    is_bin = True
            else:
                baseline_available = False
                baseline_source = git_reason if git_reason == "too_large" else "baseline_unavailable"
                if git_reason == "too_large":
                    is_bin = True
                    too_large = True
        else:
            baseline_available = False
            baseline_source = "baseline_unavailable"

        modified.append(
            WorkspaceFileChange(
                path=post_entry.abs_path,
                rel_path=rel,
                status="modified",
                is_binary=is_bin,
                too_large=too_large,
                before_exists=True,
                after_exists=True,
                before_bytes=before_bytes,
                after_bytes=post_entry.size,
                before_sha256=before_sha,
                after_sha256=after_sha,
                baseline_available=baseline_available,
                baseline_source=baseline_source,
            )
        )

    # 2. Deleted
    deleted_probe_budget = 256 if post_truncated else len(pre_state.files)
    probed = 0
    for rel in sorted(pre_state.files):
        if rel in post_files:
            continue
        pre_entry = pre_state.files[rel]
        abs_path = Path(pre_entry.abs_path)
        if has_symlink_component(root, abs_path, check_final=True):
            # Intervening parent directory or leaf became a symlink — never follow or snapshot through it.
            continue
        if post_truncated:
            # Never emit phantom deletions for files skipped because the post-scan truncated.
            if probed >= deleted_probe_budget:
                break
            probed += 1
            if os.path.lexists(pre_entry.abs_path):
                continue

        baseline = pre_state.shell_baselines.get(rel)
        before_sha = baseline.sha256 if baseline is not None else ""
        is_bin = (
            baseline.is_binary
            if baseline is not None
            else (pre_entry.size > max_file_bytes or is_binary_extension(rel))
        )
        too_large = baseline.too_large if baseline is not None else (pre_entry.size > max_file_bytes)
        already_snapshotted = pre_entry.abs_path in seen_snapshots

        if already_snapshotted:
            baseline_available = True
            baseline_source = "recovery_snapshot"
        elif baseline is not None and baseline.source == "memory_cache" and baseline.content_bytes is not None:
            baseline_available = True
            baseline_source = "memory_cache"
            if recovery is not None and hasattr(recovery, "snapshot_bytes"):
                try:
                    rec = recovery.snapshot_bytes(
                        abs_path,
                        baseline.content_bytes,
                        reason="pre-modification",
                        source="run_shell",
                    )
                    if rec is not None:
                        baseline_source = "recovery_snapshot"
                except Exception:  # noqa: BLE001
                    pass
        elif pre_state.shell_baseline_mode == "git_head":
            git_bytes, git_reason = read_git_head_bytes(root, rel, max_file_bytes=max_file_bytes)
            if git_bytes is not None:
                baseline_available = True
                baseline_source = "git_head"
                before_sha = bytes_sha256(git_bytes)
                if not is_bin and is_binary_bytes(git_bytes):
                    is_bin = True
            else:
                baseline_available = False
                baseline_source = git_reason if git_reason == "too_large" else "baseline_unavailable"
        else:
            baseline_available = False
            baseline_source = "baseline_unavailable"

        deleted.append(
            WorkspaceFileChange(
                path=pre_entry.abs_path,
                rel_path=rel,
                status="deleted",
                is_binary=is_bin,
                too_large=too_large,
                before_exists=True,
                after_exists=False,
                before_bytes=pre_entry.size,
                after_bytes=0,
                before_sha256=before_sha,
                after_sha256="",
                baseline_available=baseline_available,
                baseline_source=baseline_source,
            )
        )

    truncated = bool(pre_state.truncated or post_truncated)
    truncation_reason = pre_state.truncation_reason or post_reason
    return PostTurnWorkspaceDiff(
        workspace=str(root),
        added=added,
        modified=modified,
        deleted=deleted,
        truncated=truncated,
        truncation_reason=truncation_reason,
        scan_ms=scan_ms,
        total_files=len(post_files),
        pre_turn_message_count=pre_state.pre_turn_message_count,
        shell_baseline_mode=pre_state.shell_baseline_mode,
    )
