"""Secret store — one canonical, file-backed store for connector/MCP credentials.

Design (from OpenClaw): secrets **never enter the model's context, prompts, or traces**.
The store holds profiles keyed by `connector[:account]`; values may be literals OR
`${ENV_VAR}` references resolved at read time from the process env / `~/.config/coworker/.env`.

v1 is a `0600` JSON file behind this interface; the interface is what callers depend on, so
a Keychain / age-encrypted backend can swap in later without touching them.
"""

from __future__ import annotations

import errno
import json
import os
import re
import secrets as _stdlib_secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_IS_WINDOWS = sys.platform == "win32"

#: The product's base space on macOS/Linux, shown verbatim in the GUI. `state/` (secrets, db,
#: prefs) and `sessions/` (per-conversation working dirs) both live inside it.
DEFAULT_BASE_SPACE = "~/.kdnawork"
STATE_SUBDIR = "state"
SCRATCH_SUBDIR = "sessions"


def explicit_state_dir() -> Optional[Path]:
    """`$COWORKER_STATE_DIR` when it is set, else None (the default location applies)."""
    raw = os.environ.get("COWORKER_STATE_DIR")
    return Path(raw).expanduser() if raw else None


def base_space_text() -> str:
    """The product's base space as the string the GUI shows — and the root the state dir and the
    per-conversation scratch dirs are derived from.

    Resolution order:
    1. `$COWORKER_STATE_DIR` — an explicit, isolated instance owns its own base space: the base
       space **is** that state dir, so `sessions/` and the owner lock land under it. Without this
       a soak/second instance would keep creating conversations in the shared `~/.kdnawork`.
    2. Windows: `%APPDATA%\\kdnawork` (same dir as the state — see `state_dir`).
    3. macOS / Linux: `~/.kdnawork` — verbatim, byte-identical to the pre-isolation default.
    """
    explicit = explicit_state_dir()
    if explicit is not None:
        return str(explicit)
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return str(Path(appdata) / "kdnawork")
    return DEFAULT_BASE_SPACE


def base_space() -> Path:
    """`base_space_text()` as a path (may not exist yet)."""
    return Path(base_space_text()).expanduser()


def scratch_base_text() -> str:
    """Default common area for per-conversation scratch dirs: `<base space>/sessions`."""
    return str(Path(base_space_text()) / SCRATCH_SUBDIR)


def scratch_base() -> Path:
    """`scratch_base_text()` as a path (prefs `scratch_base` may override it per instance)."""
    return Path(scratch_base_text()).expanduser()


def state_dir() -> Path:
    """Where coworker keeps its state — the one cross-platform source of truth.

    Resolution order:
    1. `$COWORKER_STATE_DIR` — explicit override on any OS (used by tests/sidecars).
    2. Windows: `%APPDATA%\\kdnawork` (e.g. `C:\\Users\\You\\AppData\\Roaming\\kdnawork`).
    3. macOS / Linux: `~/.kdnawork/state` — inside the app's BASE SPACE.

    The base space is what the product owns outright: `state/` holds secrets/db/prefs, and
    `sessions/` holds per-conversation working dirs (see `base_space_text` / `scratch_base_text`
    — an explicit `COWORKER_STATE_DIR` moves the base space with the state). The Tauri shell
    mirrors this path (src-tauri/src/lib.rs) so desktop.json/logs land in the same place; the
    legacy `~/.config/coworker` is migrated once (see migrate_legacy_state).
    """
    explicit = explicit_state_dir()
    if explicit is not None:
        return explicit
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "kdnawork"
    default = Path.home() / ".kdnawork" / STATE_SUBDIR
    migrate_legacy_state(default)
    return default


def _sqlite_main_name(name: str) -> str | None:
    for suffix in ("-wal", "-shm", "-journal"):
        if name.endswith(suffix):
            name = name.removesuffix(suffix)
            break
    return name if Path(name).suffix in {".db", ".sqlite", ".sqlite3"} else None


def migrate_legacy_state(new_dir: Path) -> None:
    """Move legacy state into an uninitialized default store, leaving shell files in place.

    Two initialized stores stay separate. A conversation index, its logs and each
    SQLite main file and journals are state from the same installation.
    """
    legacy = Path.home() / ".config" / "coworker"
    if not legacy.is_dir():
        return
    try:
        if legacy.resolve().is_relative_to(new_dir.resolve()):
            return  # already migrated (defensive)
    except OSError:
        return
    try:
        children = list(legacy.iterdir())
        names = {child.name for child in children}
        databases = {main for name in names if (main := _sqlite_main_name(name)) is not None}
        if databases - names:
            return  # A journal without its main file cannot migrate on its own.
        if (databases or "conversations" in names) and new_dir.is_dir() and any(
            child.name == "conversations" or _sqlite_main_name(child.name) is not None
            for child in new_dir.iterdir()
        ):
            return
        new_dir.mkdir(parents=True, exist_ok=True)
        for child in children:
            dst = new_dir / child.name
            if dst.exists():
                continue  # never clobber the new location
            shutil.move(str(child), str(dst))
        legacy.rmdir()  # only removes if fully emptied
    except OSError:
        pass  # a failed migration must never break startup; the legacy dir stays put


def _load_dotenv(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


def _restrict_to_user(path: Path, *, is_dir: bool) -> None:
    """Restrict a path so only the current user can access it.

    POSIX expresses this with mode bits (0700 dir / 0600 file). Windows has no such bits —
    `os.chmod` there only toggles the read-only flag, so a 0600 chmod is a silent no-op and
    the file inherits broad ACLs (SYSTEM, Administrators, …). Use an ACL instead: strip
    inherited entries and grant the current user alone. Best-effort on Windows so a transient
    icacls failure never blocks saving a key."""
    if _IS_WINDOWS:
        user = os.environ.get("USERNAME")
        if not user:
            return
        domain = os.environ.get("USERDOMAIN")
        account = f"{domain}\\{user}" if domain else user
        # A directory grant MUST be inheritable — (OI) object-inherit for files, (CI)
        # container-inherit for subdirs — so everything created inside (the SQLite stores,
        # conversations, …) inherits the user's access. Without these flags, /inheritance:r
        # leaves the directory with a non-inheritable ACE and any child file ends up with an
        # empty DACL → sqlite3 "unable to open database file", crashing the server on launch.
        grant = f"{account}:(OI)(CI)F" if is_dir else f"{account}:F"
        try:
            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", grant],
                capture_output=True,
                check=False,
            )
        except OSError:
            pass
        return
    os.chmod(path, 0o700 if is_dir else 0o600)


_DARWIN_SYSTEM_SYMLINKS = frozenset({"/tmp", "/var", "/etc"})


def _is_symlink_path(p: Path) -> bool:
    try:
        st = os.lstat(p)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PermissionError(f"Refusing to write through symlink: {p.name}") from exc
        return False
    return stat.S_ISLNK(st.st_mode)


def _check_path_and_all_ancestors(abs_target: Path) -> None:
    if _is_symlink_path(abs_target):
        raise PermissionError(f"Refusing to write through symlink: {abs_target.name}")
    probe = abs_target.parent
    while True:
        if _is_symlink_path(probe):
            if not (sys.platform == "darwin" and str(probe) in _DARWIN_SYSTEM_SYMLINKS):
                raise PermissionError(
                    f"Refusing to write under symlinked directory: {probe.name}"
                )
        nxt = probe.parent
        if nxt == probe:
            break
        probe = nxt


def _reject_symlink_target(target: Path) -> None:
    """Refuse writes when the target file or ANY ancestor directory up to `/` is a symlink.

    On macOS, system symlinks ``/tmp``, ``/var``, and ``/etc`` are exempted when they appear
    as ancestor directories (never as the target file itself).
    """
    expanded = target.expanduser()
    raw_abs = expanded if expanded.is_absolute() else Path(os.getcwd()) / expanded
    _check_path_and_all_ancestors(raw_abs)
    if ".." in raw_abs.parts:
        anchor = raw_abs.anchor
        base = Path(anchor) if anchor else Path(".")
        parts = raw_abs.parts[1:] if anchor else raw_abs.parts
        stack: list[str] = []
        for part in parts:
            if part in ("", "."):
                continue
            if part == "..":
                if stack:
                    stack.pop()
                continue
            stack.append(part)
            cur = base.joinpath(*stack)
            if _is_symlink_path(cur):
                if not (sys.platform == "darwin" and str(cur) in _DARWIN_SYSTEM_SYMLINKS):
                    raise PermissionError(
                        f"Refusing to write under symlinked directory: {cur.name}"
                    )
    norm_abs = Path(os.path.normpath(str(raw_abs)))
    if norm_abs != raw_abs:
        _check_path_and_all_ancestors(norm_abs)


def write_private_text(path: str | Path, content: str) -> Path:
    """Atomically write a user-only text file using the SecretStore's OS protections."""
    target = Path(path).expanduser()
    _reject_symlink_target(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_target(target)
    try:
        _restrict_to_user(target.parent, is_dir=True)
    except OSError:
        pass
    tmp = target.with_name(f".{target.name}.{_stdlib_secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(tmp, flags, 0o600)
    try:
        handle = os.fdopen(fd, "w", encoding="utf-8")
    except Exception:
        os.close(fd)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    try:
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        _restrict_to_user(tmp, is_dir=False)
        _reject_symlink_target(target)
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


class SecretStore:
    """File-backed secret store. Reads resolve `${VAR}` refs; status never leaks values."""

    def __init__(self, path: Optional[str | Path] = None) -> None:
        self.path = Path(path).expanduser() if path else state_dir() / "secrets.json"
        self._dotenv_path = self.path.parent / ".env"
        self._lock = threading.Lock()

    # -- reads ------------------------------------------------------------------
    def get(self, profile: str) -> Optional[dict[str, Any]]:
        """Return a profile with `${VAR}` refs resolved, or None if absent."""
        data = self._read().get(profile)
        if data is None:
            return None
        return self.resolve(data)

    def resolve(self, value: Any) -> Any:
        """Resolve `${VAR}` refs in a value (recursively) from env + the local `.env`."""
        env = _load_dotenv(self._dotenv_path)

        def _walk(v: Any) -> Any:
            if isinstance(v, str):
                return _REF.sub(
                    lambda m: os.environ.get(m.group(1))
                    or env.get(m.group(1))
                    or m.group(0),
                    v,
                )
            if isinstance(v, dict):
                return {k: _walk(x) for k, x in v.items()}
            if isinstance(v, list):
                return [_walk(x) for x in v]
            return v

        return _walk(value)

    def missing_placeholders(self, value: Any) -> set[str]:
        """Names of `${VAR}` refs in `value` (recursively) that resolve to nothing from
        env + the local `.env` — for add-time validation (B5 §2.1: flag a config whose
        ${VAR} would silently fail at runtime)."""
        env = _load_dotenv(self._dotenv_path)

        def _walk(v: Any) -> set[str]:
            if isinstance(v, str):
                return {m for m in _REF.findall(v) if not (os.environ.get(m) or env.get(m))}
            if isinstance(v, dict):
                out: set[str] = set()
                for x in v.values():
                    out |= _walk(x)
                return out
            if isinstance(v, list):
                out: set[str] = set()
                for x in v:
                    out |= _walk(x)
                return out
            return set()

        return _walk(value)

    def status(self) -> list[dict[str, Any]]:
        """Profile metadata only — **never** the secret values themselves."""
        out: list[dict[str, Any]] = []
        for profile, data in self._read().items():
            data = data if isinstance(data, dict) else {}
            expires = data.get("expires")
            expired = isinstance(expires, (int, float)) and expires < time.time()
            out.append(
                {
                    "profile": profile,
                    "type": data.get("type"),
                    "account": data.get("account_id"),
                    "expired": bool(expired),
                }
            )
        return out

    # -- writes -----------------------------------------------------------------
    def put(self, profile: str, data: dict[str, Any]) -> None:
        with self._lock:
            store = self._read()
            store[profile] = data
            self._write(store)

    def delete(self, profile: str) -> bool:
        with self._lock:
            store = self._read()
            if profile not in store:
                return False
            del store[profile]
            self._write(store)
            return True

    # -- internals --------------------------------------------------------------
    def _read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _write(self, store: dict[str, Any]) -> None:
        write_private_text(self.path, json.dumps(store, indent=2))
