"""FakeSlack — a local, controllable Slack test double (Web API + Socket Mode).

See :mod:`coworker.testing.fake_slack.server` and ``tests/test_fake_slack.py``.
"""

from __future__ import annotations

from .server import FakeSlack

__all__ = ["FakeSlack"]
