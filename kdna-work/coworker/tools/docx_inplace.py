"""Publish a checked Word revision in place while retaining competing saves."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import stat
import sys
from pathlib import Path
from typing import Callable
from uuid import uuid4

from ..office_preview import MAX_ARCHIVE_BYTES
from ..projects.delivery import _directory
from .docx_revision import DocxRevisionError

_SWAP_SYMBOLS = {"darwin": "renameatx_np", "linux": "renameat2"}
_SWAP = 2  # RENAME_SWAP on macOS, RENAME_EXCHANGE on Linux.
_UNSUPPORTED = "This filesystem cannot safely update a Word file in place. Save a separate copy."


class DocxInPlaceConflict(DocxRevisionError):
    def __init__(self, retained_path: Path | None = None) -> None:
        message = "The Word file changed during the update. Read the current file before retrying."
        if retained_path is not None:
            message += " A competing version was kept at retained_path."
        super().__init__("docx_target_conflict", message)
        self.retained_path = retained_path


def _swap_names(directory: int, left: str, right: str) -> None:
    symbol = _SWAP_SYMBOLS.get(sys.platform, "")
    swap = getattr(ctypes.CDLL(None, use_errno=True), symbol, None) if symbol else None
    if swap is None:
        raise DocxRevisionError("docx_in_place_unsupported", _UNSUPPORTED)
    swap.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    swap.restype = ctypes.c_int
    if swap(directory, os.fsencode(left), directory, os.fsencode(right), _SWAP) != 0:
        error = ctypes.get_errno()
        if error in {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}:
            raise DocxRevisionError("docx_in_place_unsupported", _UNSUPPORTED)
        raise OSError(error, os.strerror(error))


def _try_swap(directory: int, left: str, right: str) -> bool:
    try:
        _swap_names(directory, left, right)
    except (OSError, DocxRevisionError):
        return False
    return True


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _signature(info: os.stat_result) -> tuple[int, ...]:
    # Atomic exchange can update ctime even for an otherwise unchanged entry.
    return (*_identity(info), info.st_mode, info.st_uid, info.st_gid, info.st_size, info.st_mtime_ns)


def _entry(directory: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _same_entry(directory: int, name: str, expected: os.stat_result | None) -> bool:
    info = _entry(directory, name)
    return info is not None and expected is not None and _signature(info) == _signature(expected)


def _read_version(directory: int, name: str, *, writable: bool = False) -> tuple[os.stat_result, str]:
    flags = os.O_RDWR if writable else os.O_RDONLY
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as handle:
        before = os.fstat(handle.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_ARCHIVE_BYTES:
            raise DocxInPlaceConflict()
        digest = hashlib.sha256()
        remaining = MAX_ARCHIVE_BYTES + 1
        while remaining and (block := handle.read(min(remaining, 64 * 1024))):
            digest.update(block)
            remaining -= len(block)
        after = os.fstat(handle.fileno())
        if (not remaining or before.st_ctime_ns != after.st_ctime_ns or _signature(before) != _signature(after)
                or MAX_ARCHIVE_BYTES + 1 - remaining != after.st_size or not _same_entry(directory, name, after)):
            raise DocxInPlaceConflict()
    return after, digest.hexdigest()


def _current_matches(directory: int, name: str, expected: os.stat_result, digest: str) -> bool:
    try:
        current, current_digest = _read_version(directory, name)
    except (OSError, DocxInPlaceConflict):
        return False
    return _signature(current) == _signature(expected) and current_digest == digest


def _conflict_copy(directory: int, target: Path, staged: str) -> DocxInPlaceConflict:
    info = _entry(directory, staged)
    return DocxInPlaceConflict(target.with_name(staged) if info and stat.S_ISREG(info.st_mode) else None)


def replace_docx_in_place(target: Path, payload: bytes, *, expected_sha256: str) -> None:
    replace_file_in_place(target, payload, expected_sha256=expected_sha256, temporary_prefix=".work-word-")


def replace_file_in_place(
    target: Path, payload: bytes, *, expected_sha256: str,
    cancelled: Callable[[], bool] | None = None, temporary_prefix: str = ".work-review-",
) -> None:
    """Exchange names atomically, then verify the actual entry that was displaced."""
    if sys.platform not in _SWAP_SYMBOLS:
        raise DocxRevisionError("docx_in_place_unsupported", _UNSUPPORTED)
    import fcntl

    with _directory(target.parent) as directory:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DocxInPlaceConflict() from exc
        _replace_in_directory(directory, target, payload, expected_sha256, cancelled, temporary_prefix)


def _replace_in_directory(
    directory: int, target: Path, payload: bytes, expected_sha256: str,
    cancelled: Callable[[], bool] | None, temporary_prefix: str,
) -> None:
    try:
        before, before_digest = _read_version(directory, target.name, writable=True)
    except PermissionError as exc:
        raise DocxRevisionError("docx_target_not_writable", "The Word file itself must allow writing.") from exc
    except OSError as exc:
        raise DocxInPlaceConflict() from exc
    if before_digest != expected_sha256:
        raise DocxInPlaceConflict()

    staged = f"{temporary_prefix}{uuid4().hex}{target.suffix}"
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    disposable = os.fstat(fd)
    try:
        with os.fdopen(fd, "wb") as handle:
            try:
                handle.write(payload)
                handle.flush()
                stage_info = os.fstat(handle.fileno())
                if (stage_info.st_uid, stage_info.st_gid) != (before.st_uid, before.st_gid):
                    os.fchown(handle.fileno(), before.st_uid, before.st_gid)
                os.fchmod(handle.fileno(), stat.S_IMODE(before.st_mode))
                os.fsync(handle.fileno())
            finally:
                disposable = os.fstat(handle.fileno())
        candidate = disposable
        with _directory(target.parent) as current_directory:
            if (_identity(os.fstat(directory)) != _identity(os.fstat(current_directory))
                    or not _same_entry(directory, target.name, before)
                    or (cancelled is not None and cancelled())):
                raise DocxInPlaceConflict()
        try:
            _swap_names(directory, staged, target.name)
        except FileNotFoundError as exc:
            raise DocxInPlaceConflict() from exc
        disposable = None  # This name now holds the real displaced entry.
        candidate_digest = hashlib.sha256(payload).hexdigest()
        displaced = _entry(directory, staged)
        if _current_matches(directory, staged, before, expected_sha256):
            if _current_matches(directory, target.name, candidate, candidate_digest):
                os.fsync(directory)
                disposable = displaced
                return
            raise _conflict_copy(directory, target, staged)

        if (_current_matches(directory, target.name, candidate, candidate_digest)
                and _try_swap(directory, staged, target.name)):
            if _current_matches(directory, staged, candidate, candidate_digest):
                disposable = candidate
                raise DocxInPlaceConflict()
            # A second writer won the rollback boundary. Keep both versions and
            # restore the later save when the name is still the first displaced entry.
            if _same_entry(directory, target.name, displaced):
                _try_swap(directory, staged, target.name)
        raise _conflict_copy(directory, target, staged)
    finally:
        if _same_entry(directory, staged, disposable):
            try:
                os.unlink(staged, dir_fd=directory)
            except FileNotFoundError:
                pass
