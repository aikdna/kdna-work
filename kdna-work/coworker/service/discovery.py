"""The `<state>/service.json` discovery record + its health probe.

The state directory has exactly one owner at a time (`coworker.state_owner`). That owner
publishes where it is listening and which token it wants, so:

* a **desktop shell** that finds the state already owned can attach to the running service
  instead of starting a second server, and
* an operator (`kdna-work-service status`) can see what is actually running.

The file holds the sidecar token, so it is written `0600` inside the (already `0700`) state
dir and is never logged. `probe()` is deliberately paranoid: a record is only "real" if the
pid is alive, its process-start identity still matches (no PID reuse), the port accepts a
connection, and `GET /v1/health` answers 200.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..secrets import state_dir as default_state_dir
from ..state_owner import process_start_identity

DISCOVERY_FILENAME = "service.json"
PROBE_TIMEOUT_SECONDS = 1.5


@dataclass
class ServiceRecord:
    pid: int
    port: int
    host: str = "127.0.0.1"
    token: str = ""
    mode: str = "standalone"  # "standalone" (managed/owner) | "sidecar" (GUI-spawned owner)
    standalone: bool = True
    state_dir: str = ""
    version: str = ""
    pid_started_at: str = ""
    started_at: float = field(default_factory=time.time)
    log_file: str = ""
    label: str = ""

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def ws_url(self) -> str:
        return f"ws://{self.host}:{self.port}"

    def pid_alive(self) -> bool:
        if self.pid <= 0:
            return False
        try:
            os.kill(self.pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        if not self.pid_started_at:
            return True
        current = process_start_identity(self.pid)
        return (not current) or current == self.pid_started_at

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Any) -> Optional["ServiceRecord"]:
        if not isinstance(raw, dict):
            return None
        try:
            record = cls(
                pid=int(raw.get("pid") or 0),
                port=int(raw.get("port") or 0),
                host=str(raw.get("host") or "127.0.0.1"),
                token=str(raw.get("token") or ""),
                mode=str(raw.get("mode") or ""),
                standalone=bool(raw.get("standalone", True)),
                state_dir=str(raw.get("state_dir") or ""),
                version=str(raw.get("version") or ""),
                pid_started_at=str(raw.get("pid_started_at") or ""),
                started_at=float(raw.get("started_at") or 0.0),
                log_file=str(raw.get("log_file") or ""),
                label=str(raw.get("label") or ""),
            )
        except (TypeError, ValueError):
            return None
        return record if record.port > 0 else None


def discovery_path(state: Optional[str | Path] = None) -> Path:
    base = Path(state) if state is not None else default_state_dir()
    return base / DISCOVERY_FILENAME


def write_discovery(record: ServiceRecord, state: Optional[str | Path] = None) -> Path:
    path = discovery_path(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(record.to_dict(), indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return path


def read_discovery(state: Optional[str | Path] = None) -> Optional[ServiceRecord]:
    try:
        raw = json.loads(discovery_path(state).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    return ServiceRecord.from_dict(raw)


def clear_discovery(state: Optional[str | Path] = None, *, pid: Optional[int] = None) -> bool:
    """Remove the record, but only if it still belongs to `pid` (never clobber a successor)."""
    path = discovery_path(state)
    if pid is not None:
        record = read_discovery(state)
        if record is not None and record.pid != pid:
            return False
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def probe(
    record: Optional[ServiceRecord],
    *,
    timeout: float = PROBE_TIMEOUT_SECONDS,
) -> tuple[bool, str]:
    """Is `record` a live, answering server? Returns `(ok, reason)`."""
    if record is None:
        return False, "no discovery record"
    if not record.pid_alive():
        return False, f"pid {record.pid} is gone (or was recycled)"
    try:
        with socket.create_connection((record.host, record.port), timeout=timeout):
            pass
    except OSError as exc:
        return False, f"port {record.port} is not accepting connections ({exc.__class__.__name__})"
    conn = http.client.HTTPConnection(record.host, record.port, timeout=timeout)
    try:
        headers = {"x-kdna-work-token": record.token} if record.token else {}
        conn.request("GET", "/v1/health", headers=headers)
        response = conn.getresponse()
        body = response.read(4096)
        if response.status != 200:
            return False, f"GET /v1/health returned {response.status}"
        try:
            payload = json.loads(body.decode("utf-8", "replace") or "{}")
        except json.JSONDecodeError:
            return False, "GET /v1/health returned a non-JSON body"
        if payload.get("status") != "ok":
            return False, f"GET /v1/health reported status={payload.get('status')!r}"
        return True, "ok"
    except (OSError, http.client.HTTPException) as exc:
        return False, f"GET /v1/health failed ({exc.__class__.__name__})"
    finally:
        conn.close()
