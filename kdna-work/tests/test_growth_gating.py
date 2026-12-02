"""G4 · 记忆抽取门控正确性 (owner ruling 2026-09-25): skip active/too-short sessions, redact
before the call, and never spend when the configured usage ceiling is reached.

`[growth].enabled` must stay **false** by default — turning it on is a product decision, not this
unit's business — so every test here also pins that default.

RED before this change, by observation (file:line in the finding): `build_turn_digest` copied the
turn text verbatim into the model request, `TurnReflector.reflect` never consulted the usage
ceiling, and `manager._maybe_reflect` scheduled on cadence alone without looking at whether the
session was still running or parked.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from coworker.growth.reflector import (
    GrowthConfig,
    TurnReflector,
    build_turn_digest,
    make_reflector,
)
from coworker.memory.bounded import BoundedMemoryStore

SECRET = "sk-live-abcdefghijklmnop0123456789"
BEARER = "Bearer abcdefghijklmnopqrstuvwx"


def _messages(user: str, assistant: str = "done, nothing special") -> list[dict]:
    return [
        {"role": "user", "content": user},
        {"role": "assistant", "content": assistant},
    ]


class _Provider:
    def __init__(self, reply: str = "NONE"):
        self.reply = reply
        self.requests: list[list[dict]] = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.requests.append(messages)
        return SimpleNamespace(text=self.reply)


@pytest.fixture()
def memory(tmp_path) -> BoundedMemoryStore:
    return BoundedMemoryStore(root=tmp_path / "memory")


# --------------------------------------------------------------------------- #
# 生成前脱敏
# --------------------------------------------------------------------------- #


#: One credential shape per row, all black-box through `build_turn_digest` so the old code fails by
#: the *leak* (assertion), not by a missing import.
@pytest.mark.parametrize(
    "text, leak",
    [
        (f"here is my key {SECRET} ok?", SECRET),
        (f"Authorization: {BEARER}", "abcdefghijklmnopqrstuvwx"),
        ("api_key=abcdef0123456789", "abcdef0123456789"),
        ("password: hunter2hunter2", "hunter2hunter2"),
        ("AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
    ],
)
def test_credential_shaped_values_are_masked(text, leak):
    digest = build_turn_digest(_messages(text, "y" * 400), max_chars=4000)
    payload = json.dumps(digest, ensure_ascii=False)
    assert leak not in payload, f"{leak!r} rode along in the digest"
    assert "[redacted]" in payload


def test_ordinary_text_is_untouched():
    text = "把那份报告改成 8 月口径，顺便看看 sk- 前缀是什么意思"
    digest = build_turn_digest(_messages(text, "y" * 400), max_chars=4000)
    assert digest["redactions"] == 0 and digest["user"] == text


def test_the_digest_is_masked_and_reports_how_many_spans():
    digest = build_turn_digest(_messages(f"用这个 key：{SECRET}"), max_chars=2000)
    assert SECRET not in json.dumps(digest, ensure_ascii=False)
    assert digest["redactions"] >= 1 and "[redacted]" in digest["user"]


def test_the_reflector_never_sends_the_raw_secret(memory):
    provider = _Provider()
    reflector = TurnReflector(
        provider, memory=memory, model="m", config=GrowthConfig(enabled=True)
    )
    # Long enough that the trivial-turn gate does not skip it — the point here is the *payload*.
    digest = build_turn_digest(_messages(f"token={SECRET}", "y" * 400), max_chars=2000)
    reflector.reflect(digest, session_id="s1")
    sent = json.dumps(provider.requests, ensure_ascii=False)
    assert provider.requests, "the turn must actually be reflected for this assertion to mean anything"
    assert SECRET not in sent and "[redacted]" in sent


# --------------------------------------------------------------------------- #
# 活跃 / 过短会话不做
# --------------------------------------------------------------------------- #


def test_a_trivial_turn_is_skipped(memory):
    provider = _Provider()
    reflector = TurnReflector(
        provider, memory=memory, model="m", config=GrowthConfig(enabled=True)
    )
    digest = build_turn_digest(_messages("thanks", "you're welcome"), max_chars=2000)
    outcome = reflector.reflect(digest, session_id="s1")
    assert outcome.skipped == "trivial_turn" and not outcome.attempted
    assert provider.requests == []


def test_the_default_stays_off(tmp_path):
    """`[growth].enabled` is a product decision: this unit must not turn it on."""
    assert GrowthConfig().enabled is False
    store = BoundedMemoryStore(root=tmp_path / "memory")
    assert make_reflector({}, provider=_Provider(), memory=store) is None
    assert make_reflector({"enabled": False}, provider=_Provider(), memory=store) is None


def test_masking_does_not_shrink_a_real_turn_into_trivial():
    """The length verdicts weigh what the person wrote, not the masked copy."""
    short_with_secret = build_turn_digest(_messages(f"token={SECRET}"), max_chars=2000)
    assert short_with_secret["chars"] > 0
    assert short_with_secret["user"].strip() == "token=[redacted]"


# --------------------------------------------------------------------------- #
# 低额度不做
# --------------------------------------------------------------------------- #


def test_a_reached_usage_ceiling_skips_the_call(monkeypatch, memory):
    from coworker import usage as usage_module
    from coworker.growth.reflector import budget_blocked

    def boom(*args, **kwargs):
        raise usage_module.UsageLimitExceeded("daily token limit reached (100/100)")

    monkeypatch.setattr(usage_module, "check_limits", boom)
    assert "token limit reached" in budget_blocked()
    provider = _Provider()
    reflector = TurnReflector(
        provider, memory=memory, model="m", config=GrowthConfig(enabled=True)
    )
    digest = build_turn_digest(_messages("x" * 400, "y" * 400), max_chars=4000)
    outcome = reflector.reflect(digest, session_id="s1")
    assert provider.requests == [], "a background call must not spend past the user's ceiling"
    assert outcome.skipped == "budget" and not outcome.attempted


def test_no_ceiling_means_no_gate(monkeypatch, memory):
    from coworker import usage as usage_module
    from coworker.growth.reflector import budget_blocked

    monkeypatch.setattr(usage_module, "check_limits", lambda *a, **k: None)
    assert budget_blocked() == ""
    provider = _Provider()
    reflector = TurnReflector(
        provider, memory=memory, model="m", config=GrowthConfig(enabled=True)
    )
    digest = build_turn_digest(_messages("x" * 400, "y" * 400), max_chars=4000)
    outcome = reflector.reflect(digest, session_id="s1")
    assert outcome.attempted is True and len(provider.requests) == 1


def test_a_broken_ledger_is_not_a_gate(monkeypatch, memory):
    """Metering is best-effort ('default off'); a broken ledger must not silence growth forever."""
    from coworker import usage as usage_module
    from coworker.growth.reflector import budget_blocked

    def broken(*args, **kwargs):
        raise OSError("ledger unreadable")

    monkeypatch.setattr(usage_module, "check_limits", broken)
    assert budget_blocked() == ""


# --------------------------------------------------------------------------- #
# the driver: real manager, real session state
# --------------------------------------------------------------------------- #


def _manager(tmp_path, monkeypatch, *, enabled=True):
    from coworker.server import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path)
    manager._growth_settings = {"enabled": enabled, "every_n_turns": 1}
    return manager


def _scheduled(manager) -> list:
    return [task for task in manager._reflection_tasks if not task.done()]


def test_a_running_session_is_not_reflected(monkeypatch, tmp_path):
    manager = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(manager, "is_running", lambda session_id: True)
    monkeypatch.setattr(manager, "_engines", {"s1": SimpleNamespace(messages=[], model="m")})

    async def run():
        manager._maybe_reflect("s1")
        assert _scheduled(manager) == []
        assert manager._reflection_skips.get("s1") == "session_running"
        await asyncio.sleep(0)

    asyncio.run(run())


def test_a_parked_session_is_not_reflected(monkeypatch, tmp_path):
    manager = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(manager, "is_running", lambda session_id: False)
    monkeypatch.setattr(manager, "pending_prompt_item", lambda session_id: object())
    monkeypatch.setattr(manager, "_engines", {"s1": SimpleNamespace(messages=[], model="m")})

    async def run():
        manager._maybe_reflect("s1")
        assert _scheduled(manager) == []
        assert manager._reflection_skips.get("s1") == "session_parked"
        await asyncio.sleep(0)

    asyncio.run(run())


def test_a_reached_ceiling_is_not_reflected_through_the_driver(monkeypatch, tmp_path):
    from coworker import usage as usage_module

    manager = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(manager, "is_running", lambda session_id: False)
    monkeypatch.setattr(manager, "pending_prompt_item", lambda session_id: None)
    monkeypatch.setattr(manager, "_engines", {"s1": SimpleNamespace(messages=[], model="m")})

    def boom(*args, **kwargs):
        raise usage_module.UsageLimitExceeded("call limit reached (10/10)")

    monkeypatch.setattr(usage_module, "check_limits", boom)

    async def run():
        manager._maybe_reflect("s1")
        assert _scheduled(manager) == []
        assert manager._reflection_skips.get("s1") == "usage_limit"
        await asyncio.sleep(0)

    asyncio.run(run())


def test_a_healthy_session_is_reflected_and_the_skips_are_visible(monkeypatch, tmp_path):
    from coworker import usage as usage_module

    manager = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(manager, "is_running", lambda session_id: False)
    monkeypatch.setattr(manager, "pending_prompt_item", lambda session_id: None)
    monkeypatch.setattr(manager, "_engines", {"s1": SimpleNamespace(messages=[], model="m")})
    monkeypatch.setattr(usage_module, "check_limits", lambda *a, **k: None)

    async def run():
        manager._maybe_reflect("s1")
        scheduled = _scheduled(manager)
        assert len(scheduled) == 1, "the cadence still schedules when nothing blocks it"
        for task in scheduled:
            task.cancel()
        status = manager.growth_status()["reflection_gates"]
        assert status["skip_running_sessions"] and status["skip_parked_sessions"]
        assert status["budget_blocked"] is False
        await asyncio.sleep(0)

    asyncio.run(run())
