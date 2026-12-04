"""Persistent desktop Ed25519 identity seed for the encrypted edge.

Separation of lifetimes (kept deliberately outside ``coworker/edge/keys.py``):

* **Identity (Ed25519, 32-byte seed)** — long-lived desktop root that phones pin out of band via
  its short ``identity_fingerprint``. Stored alone in ``<state_dir>/edge_identity.key`` with mode
  ``0o600`` and atomic ``O_CREAT | O_EXCL`` creation so restarts and ``kdna-work-home ready``
  report the exact same fingerprint.
* **Epoch keys (X25519, HPKE)** — stay strictly memory-only inside :class:`EdgeKeyRing`; this
  module never receives, serializes, or touches any epoch key material.

Private bytes are never placed in exception messages, logs, or ``repr``.
"""

from __future__ import annotations

import errno
import os
import secrets
import stat
import sys
from pathlib import Path
from typing import Any, Optional

from ..secrets import _restrict_to_user
from .keys import EdgeKeyError

#: File inside ``<state_dir>`` storing the desktop's 32-byte Ed25519 identity seed.
IDENTITY_KEY_FILENAME = "edge_identity.key"

#: Exact byte length of a raw Ed25519 private seed.
IDENTITY_SEED_BYTES = 32

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)

_SUPPORTS_POSIX_DIR_FD = (
    os.name == "posix"
    and bool(_O_DIRECTORY)
    and bool(_O_NOFOLLOW)
    and os.open in os.supports_dir_fd
    and os.mkdir in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
    and os.stat in os.supports_dir_fd
)
_SUPPORTS_LINK_DIR_FD = _SUPPORTS_POSIX_DIR_FD and (os.link in os.supports_dir_fd)
_SUPPORTS_RENAME_DIR_FD = _SUPPORTS_POSIX_DIR_FD and (os.rename in os.supports_dir_fd)

_SYMLINK_DIR_ERRNOS = frozenset(
    err
    for err in (
        errno.ELOOP,
        errno.ENOTDIR,
        errno.EISDIR,
        getattr(errno, "EMLINK", None),
    )
    if err is not None
)
_SYMLINK_FILE_ERRNOS = frozenset(
    err
    for err in (
        errno.ELOOP,
        errno.EISDIR,
        errno.ENOTDIR,
        errno.ENXIO,
        errno.EPERM,
        errno.EACCES,
        getattr(errno, "EMLINK", None),
    )
    if err is not None
)


def default_identity_store_path(registry: Any) -> Optional[Path]:
    """Derive ``<state_dir>/edge_identity.key`` from a file-backed device registry."""
    reg_path = getattr(registry, "path", None)
    if not reg_path:
        return None
    return Path(reg_path).expanduser().parent / IDENTITY_KEY_FILENAME


def _normalize_target(path: str | Path) -> tuple[Path, str]:
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise EdgeKeyError(
            "edge_identity_invalid",
            "桌面边缘身份密钥路径无效（空路径或包含空字节）",
        )
    if raw.endswith(("/", "\\")):
        raise EdgeKeyError(
            "edge_identity_invalid",
            "桌面边缘身份密钥路径不能指向目录",
        )
    target = Path(raw).expanduser()
    name = target.name
    if not name or name in (".", ".."):
        raise EdgeKeyError(
            "edge_identity_invalid",
            "桌面边缘身份密钥文件名无效",
        )
    return target, name


def _canonicalize_darwin_root(abs_parent: Path) -> Path:
    """Normalize macOS root-owned ``/tmp``, ``/var``, ``/etc`` firmlink symlinks only."""
    if sys.platform != "darwin":
        return abs_parent
    parts = abs_parent.parts
    if len(parts) < 2 or parts[0] != "/" or parts[1] not in ("tmp", "var", "etc"):
        return abs_parent
    root_link = Path("/", parts[1])
    try:
        st = os.lstat(root_link)
        if (
            stat.S_ISLNK(st.st_mode)
            and st.st_uid == 0
            and os.readlink(root_link) == f"private/{parts[1]}"
        ):
            return Path("/private", parts[1], *parts[2:])
    except OSError:
        pass
    return abs_parent


def _parent_walk_components(parent: Path) -> list[str]:
    """Return path components from filesystem root to ``parent`` without collapsing symlinks."""
    if parent.is_absolute():
        abs_parent = _canonicalize_darwin_root(parent)
        return list(abs_parent.parts[1:])
    cwd = _canonicalize_darwin_root(Path(os.getcwd()))
    return [*cwd.parts[1:], *parent.parts]


def _check_non_posix_ancestors(parent: Path) -> None:
    """Reject any symlink on ``parent`` or its existing ancestors on non-POSIX platforms."""
    abs_parent = parent if parent.is_absolute() else Path(os.getcwd()) / parent
    abs_parent = _canonicalize_darwin_root(abs_parent)
    cur = Path(abs_parent.anchor) if abs_parent.anchor else Path(".")
    for part in abs_parent.parts[1:] if abs_parent.anchor else abs_parent.parts:
        if part in ("", "."):
            continue
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise EdgeKeyError(
                "edge_identity_unreadable",
                f"无法校验桌面边缘身份密钥父目录：{exc.strerror or type(exc).__name__}",
            ) from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise EdgeKeyError(
                "edge_identity_invalid",
                "桌面边缘身份密钥父目录包含符号链接或非目录路径（拒绝跟随）",
            )


def _open_parent_dir_fd(parent: Path, *, create: bool) -> Optional[int]:
    """Open ``parent`` as a pinned ``dir_fd`` without following any ancestor or parent symlink.

    Returns ``None`` when ``create=False`` and a missing directory is encountered, or when
    running on a non-POSIX platform without ``dir_fd`` support.
    """
    if not _SUPPORTS_POSIX_DIR_FD:
        _check_non_posix_ancestors(parent)
        if not parent.exists():
            if not create:
                return None
            parent.mkdir(parents=True, exist_ok=True)
            _check_non_posix_ancestors(parent)
        return None

    components = _parent_walk_components(parent)
    try:
        cur_fd = os.open("/", os.O_RDONLY | _O_DIRECTORY)
    except OSError as exc:
        raise EdgeKeyError(
            "edge_identity_unreadable",
            f"无法打开根目录校验身份密钥路径：{exc.strerror or type(exc).__name__}",
        ) from exc

    dir_flags = os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW
    try:
        for part in components:
            if part in ("", "."):
                continue
            try:
                next_fd = os.open(part, dir_flags, dir_fd=cur_fd)
            except FileNotFoundError:
                if not create:
                    os.close(cur_fd)
                    return None
                if part == "..":
                    raise EdgeKeyError(
                        "edge_identity_invalid",
                        "桌面边缘身份密钥父目录路径非法",
                    ) from None
                try:
                    os.mkdir(part, 0o700, dir_fd=cur_fd)
                except FileExistsError:
                    pass
                except OSError as mk_exc:
                    if mk_exc.errno in _SYMLINK_DIR_ERRNOS:
                        raise EdgeKeyError(
                            "edge_identity_invalid",
                            "桌面边缘身份密钥父目录包含符号链接或非目录路径（拒绝创建）",
                        ) from mk_exc
                    raise EdgeKeyError(
                        "edge_identity_unreadable",
                        f"无法创建桌面边缘身份密钥目录：{mk_exc.strerror or type(mk_exc).__name__}",
                    ) from mk_exc
                try:
                    next_fd = os.open(part, dir_flags, dir_fd=cur_fd)
                except OSError as open_exc:
                    if open_exc.errno in _SYMLINK_DIR_ERRNOS:
                        raise EdgeKeyError(
                            "edge_identity_invalid",
                            "桌面边缘身份密钥父目录包含符号链接或非目录路径（拒绝跟随）",
                        ) from open_exc
                    raise EdgeKeyError(
                        "edge_identity_unreadable",
                        f"无法打开桌面边缘身份密钥目录：{open_exc.strerror or type(open_exc).__name__}",
                    ) from open_exc
            except OSError as exc:
                if exc.errno in _SYMLINK_DIR_ERRNOS:
                    raise EdgeKeyError(
                        "edge_identity_invalid",
                        "桌面边缘身份密钥父目录包含符号链接或非目录路径（拒绝跟随）",
                    ) from exc
                raise EdgeKeyError(
                    "edge_identity_unreadable",
                    f"无法打开桌面边缘身份密钥目录：{exc.strerror or type(exc).__name__}",
                ) from exc
            os.close(cur_fd)
            cur_fd = next_fd
        return cur_fd
    except BaseException:
        try:
            os.close(cur_fd)
        except OSError:
            pass
        raise


def _safe_unlink(dir_fd: Optional[int], parent: Path, name: str) -> None:
    try:
        if dir_fd is not None:
            os.unlink(name, dir_fd=dir_fd)
        else:
            os.unlink(parent / name)
    except OSError:
        pass


def _best_effort_fsync_dir(dir_fd: Optional[int]) -> None:
    if dir_fd is None:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass


def _validate_seed(raw: bytes, display_name: str) -> bytes:
    if len(raw) != IDENTITY_SEED_BYTES:
        raise EdgeKeyError(
            "edge_identity_invalid",
            f"桌面边缘身份密钥文件 {display_name} 长度异常（应为 {IDENTITY_SEED_BYTES} 字节）："
            "拒绝静默覆盖，请检查文件或显式轮换身份密钥",
        )
    return bytes(raw)


def _validate_existing_stat(info: os.stat_result, display_name: str) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise EdgeKeyError(
            "edge_identity_invalid",
            f"桌面边缘身份密钥路径 {display_name} 不是普通文件",
        )
    if os.name == "posix":
        mode = stat.S_IMODE(info.st_mode)
        if (mode & 0o077) != 0:
            raise EdgeKeyError(
                "edge_identity_invalid",
                f"桌面边缘身份密钥文件 {display_name} 权限过宽（当前 {oct(mode)}，"
                "禁止组或其他用户访问）：拒绝静默接受，请将权限收紧为 0o600 或显式轮换身份密钥",
            )


def _read_existing_at(dir_fd: Optional[int], name: str, fallback_path: Path) -> bytes:
    """Read an existing regular identity seed file without following symlinks or blocking on FIFOs."""
    flags = os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_BINARY
    try:
        if dir_fd is not None:
            fd = os.open(name, flags, dir_fd=dir_fd)
        else:
            fd = os.open(str(fallback_path), flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        if exc.errno in _SYMLINK_FILE_ERRNOS:
            raise EdgeKeyError(
                "edge_identity_invalid",
                f"桌面边缘身份密钥路径 {name} 不可安全读取（禁止符号链接、FIFO 或目录）",
            ) from exc
        raise EdgeKeyError(
            "edge_identity_unreadable",
            f"无法读取桌面边缘身份密钥文件 {name}：{exc.strerror or type(exc).__name__}",
        ) from exc
    try:
        info = os.fstat(fd)
        _validate_existing_stat(info, name)
        chunks: list[bytes] = []
        total = 0
        while total <= IDENTITY_SEED_BYTES:
            chunk = os.read(fd, IDENTITY_SEED_BYTES + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        raw = b"".join(chunks)
    finally:
        os.close(fd)
    return _validate_seed(raw, name)


def _read_existing(path: Path) -> bytes:
    """Read an existing regular identity seed file without following parent/target symlinks or blocking."""
    target, name = _normalize_target(path)
    dir_fd = _open_parent_dir_fd(target.parent, create=False)
    if _SUPPORTS_POSIX_DIR_FD and dir_fd is None:
        raise FileNotFoundError(str(target))
    try:
        return _read_existing_at(dir_fd, name, target)
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def _write_new_temp_at(dir_fd: Optional[int], parent: Path, seed: bytes) -> str:
    """Create a brand-new ``0o600`` temp file inside verified ``dir_fd`` and fsync it."""
    if dir_fd is not None:
        try:
            os.fchmod(dir_fd, 0o700)
        except OSError:
            pass
    else:
        try:
            _restrict_to_user(parent, is_dir=True)
        except OSError:
            pass

    tmp_name = f".{IDENTITY_KEY_FILENAME}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_BINARY
    if dir_fd is not None:
        fd = os.open(tmp_name, flags, 0o600, dir_fd=dir_fd)
    else:
        fd = os.open(str(parent / tmp_name), flags, 0o600)

    try:
        view = memoryview(seed)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        if os.name == "posix" and hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        os.fsync(fd)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        _safe_unlink(dir_fd, parent, tmp_name)
        raise

    try:
        os.close(fd)
        if os.name != "posix":
            try:
                _restrict_to_user(parent / tmp_name, is_dir=False)
            except OSError:
                pass
    except BaseException:
        _safe_unlink(dir_fd, parent, tmp_name)
        raise

    return tmp_name


def read_identity_seed(path: str | Path) -> Optional[bytes]:
    """Read an existing identity seed if present, or ``None`` when absent. Never creates."""
    target, name = _normalize_target(path)
    dir_fd = _open_parent_dir_fd(target.parent, create=False)
    if _SUPPORTS_POSIX_DIR_FD and dir_fd is None:
        return None
    if not _SUPPORTS_POSIX_DIR_FD and not target.parent.exists():
        return None
    try:
        return _read_existing_at(dir_fd, name, target)
    except FileNotFoundError:
        return None
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def load_or_create_identity_seed(path: str | Path) -> bytes:
    """Load the persisted 32-byte Ed25519 identity seed, or atomically create it (``0o600``).

    Concurrent callers racing on first creation converge on the single winning file without
    overwriting each other or exposing partial bytes.
    """
    target, name = _normalize_target(path)
    dir_fd = _open_parent_dir_fd(target.parent, create=True)
    try:
        try:
            return _read_existing_at(dir_fd, name, target)
        except FileNotFoundError:
            pass

        seed = os.urandom(IDENTITY_SEED_BYTES)
        tmp_name = _write_new_temp_at(dir_fd, target.parent, seed)
        try:
            try:
                if _SUPPORTS_LINK_DIR_FD and dir_fd is not None:
                    os.link(tmp_name, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                else:
                    os.link(target.parent / tmp_name, target)
                _best_effort_fsync_dir(dir_fd)
                return seed
            except FileExistsError:
                return _read_existing_at(dir_fd, name, target)
            except OSError:
                # Filesystems without hard links fall back to direct O_CREAT | O_EXCL creation.
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_BINARY
                try:
                    if dir_fd is not None:
                        fd = os.open(name, flags, 0o600, dir_fd=dir_fd)
                    else:
                        fd = os.open(str(target), flags, 0o600)
                except FileExistsError:
                    return _read_existing_at(dir_fd, name, target)
                except OSError as open_exc:
                    if open_exc.errno in _SYMLINK_FILE_ERRNOS:
                        raise EdgeKeyError(
                            "edge_identity_invalid",
                            f"桌面边缘身份密钥路径 {name} 不可安全创建（禁止符号链接或目录）",
                        ) from open_exc
                    raise
                try:
                    view = memoryview(seed)
                    written = 0
                    while written < len(view):
                        written += os.write(fd, view[written:])
                    if os.name == "posix" and hasattr(os, "fchmod"):
                        os.fchmod(fd, 0o600)
                    os.fsync(fd)
                except BaseException:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    _safe_unlink(dir_fd, target.parent, name)
                    raise
                try:
                    os.close(fd)
                    if os.name != "posix":
                        try:
                            _restrict_to_user(target, is_dir=False)
                        except OSError:
                            pass
                except BaseException:
                    _safe_unlink(dir_fd, target.parent, name)
                    raise
                _best_effort_fsync_dir(dir_fd)
                return seed
        finally:
            _safe_unlink(dir_fd, target.parent, tmp_name)
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def rotate_identity_seed(path: str | Path) -> bytes:
    """Explicitly mint and atomically replace the persisted Ed25519 identity seed.

    Rotating the identity invalidates previously pinned desktop fingerprints; phones will need
    to re-pair against the new fingerprint.
    """
    target, name = _normalize_target(path)
    dir_fd = _open_parent_dir_fd(target.parent, create=True)
    try:
        try:
            if dir_fd is not None:
                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            else:
                st = os.lstat(target)
        except FileNotFoundError:
            st = None
        if st is not None and (stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode)):
            raise EdgeKeyError(
                "edge_identity_invalid",
                f"桌面边缘身份密钥路径 {name} 不能是符号链接或非常规文件",
            )

        seed = os.urandom(IDENTITY_SEED_BYTES)
        tmp_name = _write_new_temp_at(dir_fd, target.parent, seed)
        try:
            if _SUPPORTS_RENAME_DIR_FD and dir_fd is not None:
                os.rename(tmp_name, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            else:
                os.replace(target.parent / tmp_name, target)
            _best_effort_fsync_dir(dir_fd)
        except BaseException:
            _safe_unlink(dir_fd, target.parent, tmp_name)
            raise
        return seed
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def persisted_identity_fingerprint(path: str | Path) -> Optional[str]:
    """Return the desktop identity fingerprint for an existing seed, or ``None`` if absent."""
    seed = read_identity_seed(path)
    if seed is None:
        return None
    from .keys import desktop_identity_fingerprint, identity_public_of

    return desktop_identity_fingerprint(identity_public_of(seed))


def ensure_identity_fingerprint(path: str | Path) -> str:
    """Load (or atomically create at ``0o600``) the identity seed and return its fingerprint."""
    from .keys import desktop_identity_fingerprint, identity_public_of

    seed = load_or_create_identity_seed(path)
    return desktop_identity_fingerprint(identity_public_of(seed))


__all__ = [
    "IDENTITY_KEY_FILENAME",
    "IDENTITY_SEED_BYTES",
    "default_identity_store_path",
    "ensure_identity_fingerprint",
    "load_or_create_identity_seed",
    "persisted_identity_fingerprint",
    "read_identity_seed",
    "rotate_identity_seed",
]
