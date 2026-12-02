"""Single-owner guard for the kdna work state directory.

Why this exists (upgrade plan §4.3, P-state; stage-1 design §5.4/§6): every store under
`<state>/` assumes **one process** owns it.

* `inbox.json` — whole-file JSON plus an in-process `threading.Lock` (`coworker/inbox.py`),
  so two processes would each hold their own copy and overwrite each other's writes
  (cross-process "first responder wins" would silently stop being true).
* `automation.db` — SQLite with `check_same_thread=False` and an in-process lock
  (`coworker/automation/store.py`); a second process gets `database is locked`.
* `prefs.json` / `secrets.json` — plain JSON files, last writer wins (`coworker/secrets.py`).

So before anything else, a process that is about to *serve* the state must become its
**owner**: exactly one process at a time holds `owner.lock`.

Design
------

* POSIX: an advisory `flock(LOCK_EX | LOCK_NB)` on `<state>/owner.lock` is the authoritative
  mutex. The kernel drops it when the holder dies — even on `kill -9` — so a crashed owner
  never leaves a lock the next process cannot take.
* Portable fallback (no `fcntl`, e.g. Windows): an `O_EXCL` pid file with the owner's pid +
  process-start identity + heartbeat. A record whose pid is gone (or whose start identity no
  longer matches — PID reuse) is stale and gets reclaimed.
* The file always carries a human-readable owner record (`pid`, `process_start`, `heartbeat_at`,
  `mode`, …) so a refusal can tell the user *who* holds the state and what to do about it.
* `<state>/owner_lifecycle.jsonl` gets one append-only line per acquire / reclaim / refuse /
  release. That is how "the lock was reclaimed after a crash" or "a new version took over"
  becomes auditable after the fact, without a database.

The heartbeat is diagnostic + fallback input, never the primary mutex: a live pid with a stale
heartbeat is *not* silently evicted (it may still be writing), it is only reported.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from .secrets import state_dir as default_state_dir

LOCK_FILENAME = "owner.lock"
LIFECYCLE_FILENAME = "owner_lifecycle.jsonl"

HEARTBEAT_SECONDS = 5.0
# Why an env override exists: a test that snapshots `owner.lock` across a window shorter than the
# heartbeat used to be a coin flip (the 2026-09-19 CI red on
# `test_standalone_service.py::test_standalone_is_single_owner_runs_task_and_serves_gui_attach`).
# A test may inject a *controllable clock* here — freeze the heartbeat for the window it is
# observing — instead of hoping the window misses a beat. The heartbeat is diagnostic + fallback
# input only (a live pid is never evicted for a stale heartbeat, see `STALE_HEARTBEAT_SECONDS`),
# so a caller-set interval cannot make the lock less safe; it only changes how fresh the recorded
# `heartbeat_at` is. The 0.5s floor below still applies.
_HEARTBEAT_SECONDS_ENV = "COWORKER_OWNER_HEARTBEAT_SECONDS"
# Only used by the pid-file fallback and by status/diagnostics — a live pid is never evicted
# for a stale heartbeat alone.
STALE_HEARTBEAT_SECONDS = 45.0
_LIFECYCLE_MAX_BYTES = 1 << 20  # rotate once; the journal is evidence, not a log store
_BACKEND_ENV = "COWORKER_STATE_LOCK_BACKEND"  # "" | "flock" | "pidfile" (tests/diagnostics)


def heartbeat_seconds_default() -> float:
    """`HEARTBEAT_SECONDS`, overridable by `COWORKER_OWNER_HEARTBEAT_SECONDS` (see above)."""
    raw = os.environ.get(_HEARTBEAT_SECONDS_ENV, "").strip()
    if not raw:
        return HEARTBEAT_SECONDS
    try:
        return float(raw)
    except ValueError:  # an unparseable value is ignored, never guessed at
        return HEARTBEAT_SECONDS


def _iso(ts: Optional[float]) -> str:
    if not ts:
        return "unknown"
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))
    except (OverflowError, OSError, ValueError):
        return "unknown"


def process_start_identity(pid: int) -> str:
    """A value that changes if the OS recycles `pid` to a different process.

    Linux: field 22 of `/proc/<pid>/stat` (starttime in clock ticks).
    macOS/other POSIX: `ps -o lstart= -p <pid>` (second resolution, good enough to tell
    "same process" from "recycled pid").
    Unavailable (Windows, or a probe failure): "" — liveness then rests on the pid alone.
    """
    if pid <= 0:
        return ""
    if sys.platform.startswith("linux"):
        try:
            raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            # comm can contain spaces/parens: split after the last ')'
            return raw[raw.rindex(")") + 2 :].split()[19]
        except (OSError, ValueError, IndexError):
            return ""
    if sys.platform == "win32":
        return ""
    try:
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=3,
        )
        return " ".join(out.stdout.split())
    except (OSError, subprocess.SubprocessError):
        return ""


def pid_alive(pid: int) -> bool:
    """Liveness probe only — signal 0 delivers nothing."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # alive, owned by someone else
    except OSError:
        return False
    return True


@dataclass
class OwnerRecord:
    """Who owns `<state>` right now (or who owned it when a crash left the file behind)."""

    pid: int
    started_at: float
    heartbeat_at: float
    lock_id: str = ""
    started_clock: str = ""  # process-start identity
    host: str = ""
    mode: str = ""  # "standalone" | "sidecar" | "held" (test/diagnostic holder)
    version: str = ""
    ppid: int = 0
    argv: list[str] = field(default_factory=list)

    # -- predicates -------------------------------------------------------------
    def pid_live(self) -> bool:
        if not pid_alive(self.pid):
            return False
        if not self.started_clock:
            return True  # no identity available on this platform
        current = process_start_identity(self.pid)
        if not current:
            return True  # probe failed — do not invent a stale verdict
        return current == self.started_clock

    def heartbeat_age(self) -> float:
        return max(0.0, time.time() - float(self.heartbeat_at or 0.0))

    def heartbeat_stale(self, *, factor: float = 3.0) -> bool:
        return self.heartbeat_age() > STALE_HEARTBEAT_SECONDS * factor

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Any) -> Optional["OwnerRecord"]:
        if not isinstance(raw, dict):
            return None
        try:
            record = cls(
                pid=int(raw.get("pid") or 0),
                started_at=float(raw.get("started_at") or 0.0),
                heartbeat_at=float(raw.get("heartbeat_at") or 0.0),
                lock_id=str(raw.get("lock_id") or ""),
                started_clock=str(raw.get("started_clock") or ""),
                host=str(raw.get("host") or ""),
                mode=str(raw.get("mode") or ""),
                version=str(raw.get("version") or ""),
                ppid=int(raw.get("ppid") or 0),
                argv=[str(a) for a in (raw.get("argv") or [])],
            )
        except (TypeError, ValueError):
            return None
        return record if record.pid > 0 else None


class StateOwnedByOther(RuntimeError):
    """Another live process owns the state directory — we must not serve it."""

    def __init__(
        self,
        owner: Optional[OwnerRecord],
        *,
        lock_path: Path,
        reason: str,
    ) -> None:
        self.owner = owner
        self.lock_path = Path(lock_path)
        self.reason = reason
        super().__init__(self.human_message())

    def human_message(self) -> str:
        if self.owner is None:
            holder = "another kdna work process (the lock file holds no readable owner record)"
        else:
            age = self.owner.heartbeat_age()
            holder = (
                f"pid {self.owner.pid} (mode {self.owner.mode or 'unknown'}, "
                f"started {_iso(self.owner.started_at)}, heartbeat {age:.0f}s ago, "
                f"on {self.owner.host or 'this machine'})"
            )
        return (
            f"kdna work refused to start: the state directory is already owned by {holder}.\n"
            f"  state dir : {self.lock_path.parent}\n"
            f"  lock file : {self.lock_path}\n"
            f"  reason    : {self.reason}\n"
            "Only one process may own the state directory at a time: inbox.json, "
            "automation.db, prefs.json and secrets.json all assume a single process.\n"
            "What to do:\n"
            "  * a managed service is running → leave it alone; the desktop app attaches to it\n"
            "    (`kdna-work-service status`);\n"
            "  * a desktop app you thought you had quit → quit it (tray ▸ Quit) and retry;\n"
            "  * the owner crashed → start again: a lock whose owner is gone is reclaimed\n"
            "    automatically; `python -m coworker.state_owner status` shows the record."
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": "state_owned_by_other",
            "reason": self.reason,
            "lock_path": str(self.lock_path),
            "owner": self.owner.to_dict() if self.owner else None,
            "message": self.human_message(),
        }


def lock_path(state: Optional[str | Path] = None) -> Path:
    base = Path(state) if state is not None else default_state_dir()
    return base / LOCK_FILENAME


def lifecycle_path(state: Optional[str | Path] = None) -> Path:
    base = Path(state) if state is not None else default_state_dir()
    return base / LIFECYCLE_FILENAME


def _read_record(path: Path) -> Optional[OwnerRecord]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    return OwnerRecord.from_dict(raw)


def read_owner(state: Optional[str | Path] = None) -> Optional[OwnerRecord]:
    """Read the recorded owner without touching the lock or creating any file."""
    return _read_record(lock_path(state))


def inspect(state: Optional[str | Path] = None) -> dict[str, Any]:
    """A read-only status snapshot for `kdna-work-service status` / diagnostics."""
    path = lock_path(state)
    owner = read_owner(state)
    if owner is None:
        return {
            "state_dir": str(path.parent),
            "lock_file": str(path),
            "lock_present": path.exists(),
            "owner": None,
            "owner_live": False,
        }
    return {
        "state_dir": str(path.parent),
        "lock_file": str(path),
        "lock_present": True,
        "owner": owner.to_dict(),
        "owner_live": owner.pid_live(),
        "heartbeat_age_seconds": round(owner.heartbeat_age(), 1),
        "heartbeat_stale": owner.heartbeat_stale(),
    }


def _journal(state: Path, event: str, **fields: Any) -> None:
    """Append one line to the lifecycle journal. Never let journaling break ownership."""
    path = lifecycle_path(state)
    line = json.dumps({"at": time.time(), "at_iso": _iso(time.time()), "event": event, **fields})
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > _LIFECYCLE_MAX_BYTES:
            os.replace(path, path.with_name(path.name + ".1"))
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            os.fchmod(handle.fileno(), 0o600)
    except OSError:
        pass


def read_lifecycle(state: Optional[str | Path] = None, *, limit: int = 20) -> list[dict]:
    """Last `limit` journal entries, oldest first (read-only)."""
    path = lifecycle_path(state)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict] = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


class StateOwnerLock:
    """Acquire/release the single-owner lock for one state directory.

    `acquire()` raises `StateOwnedByOther` (with a user-readable message) instead of waiting:
    a second process must refuse or attach as a client — never quietly share the state.
    """

    def __init__(
        self,
        state: Optional[str | Path] = None,
        *,
        mode: str = "standalone",
        heartbeat_seconds: Optional[float] = None,
        backend: Optional[str] = None,
    ) -> None:
        self.state = Path(state) if state is not None else default_state_dir()
        self.mode = mode
        interval = heartbeat_seconds_default() if heartbeat_seconds is None else heartbeat_seconds
        self.heartbeat_seconds = max(0.5, float(interval))
        self._fd: Optional[int] = None
        self._owner: Optional[OwnerRecord] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._guard = threading.Lock()
        self.reclaimed_from: Optional[OwnerRecord] = None
        self.backend = self._resolve_backend(backend)

    # -- backend ----------------------------------------------------------------
    @staticmethod
    def _resolve_backend(requested: Optional[str]) -> str:
        choice = (requested or os.environ.get(_BACKEND_ENV) or "").strip().lower()
        if choice in {"flock", "pidfile"}:
            return choice
        try:
            import fcntl  # noqa: F401

            return "flock"
        except ImportError:
            return "pidfile"

    @property
    def path(self) -> Path:
        return lock_path(self.state)

    @property
    def owner(self) -> Optional[OwnerRecord]:
        return self._owner

    # -- acquire / release ------------------------------------------------------
    def acquire(self, *, force: bool = False) -> OwnerRecord:
        """Become the owner, or raise `StateOwnedByOther`.

        `force=True` (human-invoked recovery only) additionally evicts a lock whose holder is
        alive but whose heartbeat has been stale for several intervals; it is never used by
        automatic startup.
        """
        if self._owner is not None:
            raise RuntimeError("StateOwnerLock.acquire() called twice")
        self.state.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.state, 0o700)
        except OSError:
            pass
        record = (
            self._acquire_flock(force=force)
            if self.backend == "flock"
            else self._acquire_pidfile(force=force)
        )
        self._owner = record
        return record

    def _new_record(self) -> OwnerRecord:
        now = time.time()
        return OwnerRecord(
            pid=os.getpid(),
            started_at=now,
            heartbeat_at=now,
            lock_id=uuid.uuid4().hex,
            started_clock=process_start_identity(os.getpid()),
            host=socket.gethostname(),
            mode=self.mode,
            version=_version(),
            ppid=os.getppid(),
            argv=list(sys.argv[:6]),
        )

    def _acquire_flock(self, *, force: bool) -> OwnerRecord:
        import fcntl

        for _ in range(8):
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                previous = _read_record(self.path)
                os.close(fd)
                _journal(
                    self.state,
                    "refuse",
                    backend="flock",
                    reason="lock held",
                    owner=previous.to_dict() if previous else None,
                    requester={"pid": os.getpid(), "mode": self.mode},
                )
                raise StateOwnedByOther(
                    previous,
                    lock_path=self.path,
                    reason="the file lock (flock) is held by a live process",
                ) from None

            # Guard the unlink race: if a previous owner unlinked the file between our open()
            # and flock(), we now hold a lock on an orphaned inode while someone else may hold
            # the path's new inode. Re-check identity and retry.
            try:
                if os.fstat(fd).st_ino != os.stat(self.path).st_ino:
                    os.close(fd)
                    continue
            except FileNotFoundError:
                os.close(fd)
                continue

            previous = _read_record(self.path)
            record = self._new_record()
            try:
                self._write_record(fd, record)
            except OSError:
                os.close(fd)
                raise
            self._fd = fd
            self.reclaimed_from = (
                previous
                if previous is not None and previous.lock_id != record.lock_id
                else None
            )
            _journal(
                self.state,
                "reclaim" if self.reclaimed_from else "acquire",
                backend="flock",
                owner=record.to_dict(),
                previous=self.reclaimed_from.to_dict() if self.reclaimed_from else None,
                previous_was_live=bool(self.reclaimed_from and self.reclaimed_from.pid_live()),
            )
            return record

        raise StateOwnedByOther(
            _read_record(self.path),
            lock_path=self.path,
            reason="lock file kept being replaced while acquiring (repeated inode mismatch)",
        )

    def _acquire_pidfile(self, *, force: bool) -> OwnerRecord:
        for _ in range(4):
            try:
                fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                previous = _read_record(self.path)
                evictable = previous is None or not previous.pid_live()
                if not evictable and force and previous is not None and previous.heartbeat_stale():
                    evictable = True
                if not evictable:
                    reason = (
                        "the pid lock is held by a live process"
                        if previous is not None and previous.heartbeat_at
                        else "the pid lock file exists (unreadable owner record)"
                    )
                    _journal(
                        self.state,
                        "refuse",
                        backend="pidfile",
                        reason=reason,
                        owner=previous.to_dict() if previous else None,
                        requester={"pid": os.getpid(), "mode": self.mode},
                    )
                    raise StateOwnedByOther(previous, lock_path=self.path, reason=reason)
                try:
                    os.unlink(self.path)
                except FileNotFoundError:
                    pass
                except OSError as exc:  # pragma: no cover - filesystem specific
                    raise StateOwnedByOther(
                        previous,
                        lock_path=self.path,
                        reason=f"stale lock could not be removed: {exc}",
                    ) from None
                self.reclaimed_from = previous
                _journal(
                    self.state,
                    "reclaim",
                    backend="pidfile",
                    previous=previous.to_dict() if previous else None,
                    previous_was_live=bool(previous and previous.pid_live()),
                )
                continue

            record = self._new_record()
            try:
                self._write_record(fd, record)
            except OSError:
                os.close(fd)
                raise
            self._fd = fd
            _journal(
                self.state,
                "acquire",
                backend="pidfile",
                owner=record.to_dict(),
                reclaimed_previous=(
                    self.reclaimed_from.to_dict() if self.reclaimed_from else None
                ),
            )
            return record

        raise StateOwnedByOther(
            _read_record(self.path),
            lock_path=self.path,
            reason="could not claim or reclaim the pid lock after repeated attempts",
        )

    def start_heartbeat(self) -> None:
        """Keep `heartbeat_at` fresh so a live owner is distinguishable from a dead one."""
        if self._thread is not None or self._owner is None:
            return

        def beat() -> None:
            while not self._stop.wait(self.heartbeat_seconds):
                try:
                    self.refresh()
                except Exception:  # never kill the server over a heartbeat hiccup
                    pass

        self._thread = threading.Thread(target=beat, name="state-owner-heartbeat", daemon=True)
        self._thread.start()

    def refresh(self) -> None:
        with self._guard:
            if self._fd is None or self._owner is None:
                return
            self._owner.heartbeat_at = time.time()
            self._write_record(self._fd, self._owner)

    def release(self) -> None:
        self._stop.set()
        with self._guard:
            fd, owner = self._fd, self._owner
            self._fd, self._owner = None, None
            if fd is None:
                return
            try:
                if self.backend == "flock":
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
            except OSError:
                pass
        # Unlinking is best-effort: the authoritative lock is the fd/pid record, and a leftover
        # file is harmless (the next owner reclaims it). Keep the file if unlink fails.
        try:
            os.unlink(self.path)
        except OSError:
            pass
        _journal(
            self.state,
            "release",
            owner=owner.to_dict() if owner else None,
        )

    def __enter__(self) -> "StateOwnerLock":
        self.acquire()
        self.start_heartbeat()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.release()

    # -- internals --------------------------------------------------------------
    @staticmethod
    def _write_record(fd: int, record: OwnerRecord) -> None:
        payload = json.dumps(record.to_dict(), indent=2).encode("utf-8")
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, payload)
        try:
            os.fsync(fd)
        except OSError:
            pass


def _version() -> str:
    try:
        from . import __version__ as version  # type: ignore[attr-defined]

        return str(version)
    except Exception:
        return ""


def hold(
    seconds: float,
    *,
    state: Optional[str | Path] = None,
    mode: str = "held",
    backend: Optional[str] = None,
) -> int:
    """Hold the lock like a server would — used by the two-process tests and by humans."""
    lock = StateOwnerLock(state, mode=mode, backend=backend)
    try:
        owner = lock.acquire()
    except StateOwnedByOther as exc:
        print(exc.human_message(), file=sys.stderr)
        print(json.dumps(exc.to_dict(), indent=2), file=sys.stderr)
        return 3
    lock.start_heartbeat()
    print(json.dumps({"acquired": True, "owner": owner.to_dict()}, indent=2), flush=True)
    try:
        time.sleep(max(0.0, seconds))
    except KeyboardInterrupt:
        pass
    finally:
        lock.release()
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m coworker.state_owner",
        description="Inspect or hold the kdna work single-owner state lock.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="read-only owner snapshot (creates no files)")
    status.add_argument("--state", default=None)
    status.add_argument("--json", action="store_true", help="machine-readable output")

    holder = sub.add_parser("hold", help="hold the lock for N seconds (tests/diagnostics)")
    holder.add_argument("--seconds", type=float, default=10.0)
    holder.add_argument("--state", default=None)
    holder.add_argument("--mode", default="held")
    holder.add_argument("--backend", default=None, choices=["flock", "pidfile"])

    journal = sub.add_parser("journal", help="show the last lifecycle entries")
    journal.add_argument("--state", default=None)
    journal.add_argument("--limit", type=int, default=20)

    args = parser.parse_args(argv)
    if args.command == "status":
        snapshot = inspect(args.state)
        if args.json:
            print(json.dumps(snapshot, indent=2))
            return 0
        print(f"state dir  : {snapshot['state_dir']}")
        print(f"lock file  : {snapshot['lock_file']} ({'present' if snapshot['lock_present'] else 'absent'})")
        if snapshot["owner"]:
            owner = snapshot["owner"]
            print(
                f"owner      : pid {owner['pid']} mode={owner['mode']} "
                f"started={_iso(owner['started_at'])} heartbeat={snapshot['heartbeat_age_seconds']}s ago"
            )
            print(f"owner live : {snapshot['owner_live']} stale={snapshot['heartbeat_stale']}")
        else:
            print("owner      : none")
        return 0
    if args.command == "hold":
        return hold(args.seconds, state=args.state, mode=args.mode, backend=args.backend)
    if args.command == "journal":
        for entry in read_lifecycle(args.state, limit=args.limit):
            print(json.dumps(entry))
        return 0
    return 2


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess in tests
    raise SystemExit(main())
