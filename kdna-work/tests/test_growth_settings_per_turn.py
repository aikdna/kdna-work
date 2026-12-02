"""`[growth]` was read once at manager construction, so flipping the switch mid-session did nothing.

Track G · G4 (2026-09-26, 指挥裁决：取乙＝每会话读), read at `6fe4a371`. Before this change
`SessionManager.__init__` stored `growth_settings()` (`:532`) and `_maybe_reflect` (`:7452`) /
`_reflect_turn` (`:7498`) / `growth_status` (`:9793`) read that copy — editing the table while the
app was running had no effect until a restart, which is the "能力在、但不生效" family the ruling
names. `review_settings()` is already read per call (`:9351`), so this is the same shape.

RED before this change, by observation: `test_the_switch_takes_effect_in_the_same_session` scheduled
**0** reflections (the construction-time copy still said disabled), and the injection test failed
with `AttributeError: _growth_settings_now`.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from coworker import usage as usage_module


def _manager(tmp_path, monkeypatch):
    from coworker.server import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path)
    monkeypatch.setattr(manager, "is_running", lambda session_id: False)
    monkeypatch.setattr(manager, "pending_prompt_item", lambda session_id: None)
    monkeypatch.setattr(manager, "_engines", {"s1": SimpleNamespace(messages=[], model="m")})
    monkeypatch.setattr(usage_module, "check_limits", lambda *a, **k: None)
    return manager


def test_the_switch_takes_effect_in_the_same_session(monkeypatch, tmp_path):
    from coworker import config

    monkeypatch.setattr(config, "growth_settings", lambda: {"enabled": False, "every_n_turns": 1})
    manager = _manager(tmp_path, monkeypatch)  # built while the table says OFF

    # same process, same session: the user turns it on
    monkeypatch.setattr(config, "growth_settings", lambda: {"enabled": True, "every_n_turns": 1})

    async def run():
        manager._maybe_reflect("s1")
        scheduled = [task for task in manager._reflection_tasks if not task.done()]
        assert len(scheduled) == 1, "the same session must see what the table says now"
        for task in scheduled:
            task.cancel()

    asyncio.run(run())


def test_an_injected_settings_object_still_wins(monkeypatch, tmp_path):
    """Tests and embedding hosts inject the table directly; that injection keeps working."""
    manager = _manager(tmp_path, monkeypatch)
    manager._growth_settings = {"enabled": True, "every_n_turns": 3}

    assert manager._growth_settings_now() == {"enabled": True, "every_n_turns": 3}
