"""Headless home — the parts of the product that must work with no desktop app at all.

Phase 9's first acceptance is "no GUI, full chain": start the home, pair a device, deliver and
answer an inbox item, run a routine, and exchange sealed frames -- with no desktop process
anywhere in the picture. Everything a surface (GUI, phone, Slack) does through the HTTP/WS API
has a direct file-level equivalent here, because the state directory has exactly one owner and
these commands *are* the owner while they hold it.

What lives here:

* :mod:`coworker.home.cli` -- ``kdna-work-home``, the command surface;
* :mod:`coworker.home.runner` -- an in-process home (manager + scheduler + matching relay) for
  operations that need the real runtime rather than a file edit.
"""

from __future__ import annotations

__all__ = ["cli", "runner"]
