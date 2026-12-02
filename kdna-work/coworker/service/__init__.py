"""Managed-service support for the kdna work server (macOS launchd first).

Members:

* `discovery` — the `<state>/service.json` record a client (desktop shell, CLI, another
  server process) reads to find the process that owns the state, plus the health probe that
  decides whether that record is still real.
* `launchd` — generate/install/uninstall/inspect the macOS LaunchAgent that keeps the server
  running without the desktop app (Windows/Linux: design only, not implemented).
* `cli` — the `kdna-work-service` command (`run` / `install` / `uninstall` / `status` /
  `start` / `stop` / `restart` / `logs`).
"""

from .discovery import DISCOVERY_FILENAME, ServiceRecord, probe, read_discovery, write_discovery

__all__ = [
    "DISCOVERY_FILENAME",
    "ServiceRecord",
    "probe",
    "read_discovery",
    "write_discovery",
]
