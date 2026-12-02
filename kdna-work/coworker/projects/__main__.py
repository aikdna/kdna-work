"""``python -m coworker.projects`` 入口（见 ``cli.main``）。"""

from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
