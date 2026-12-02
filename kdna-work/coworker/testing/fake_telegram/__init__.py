"""FakeTelegram — a local, controllable Telegram Bot API test double.

See :mod:`coworker.testing.fake_telegram.server`.
"""

from __future__ import annotations

from .server import FakeTelegram, FakeTelegramThread

__all__ = ["FakeTelegram", "FakeTelegramThread"]
