"""Settings validate existing outbound tool sets, never a guessed global registry.

No model calls, services or engine creation by a setter. These controls keep small
tool sets usable while refusing an unsafe trigger for an affected large tool set.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from coworker.compaction import trigger_tokens
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager
from coworker.tools import ToolRegistry


class NoModelCalls(ProviderClient):
    def complete(self, **kwargs):
        raise AssertionError("settings validation must not call a model")

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return SessionManager(workspace=tmp_path / "ws", data_dir=tmp_path / "data")


def registry_with_schemas(count, description_size):
    registry = ToolRegistry()
    for index in range(count):
        def inspect_material():
            return "unused"

        name = f"inspect_material_{index}"
        inspect_material.__name__ = name
        registry.register(inspect_material, schema={
            "type": "function",
            "function": {
                "name": name, "description": "x" * description_size,
                "parameters": {"type": "object", "properties": {}},
            },
        })
    return registry


def cache_engine(manager, sid, *, model="test:small", registry=None, loading="eager"):
    engine = TurnEngine(
        provider=NoModelCalls(), registry=registry or registry_with_schemas(2, 80),
        permissions=PermissionEngine(workspace_root=Path(manager.default_workspace)), model=model,
        instructions="Work on the named task. " * 8, tool_loading=loading,
    )
    engine.compaction_settings = manager.compaction_settings
    manager._engines[sid] = engine
    return engine


def seed_prefs(manager, **changes):
    manager._prefs.update(changes)
    manager._save_prefs()
    return deepcopy(manager._prefs), manager._prefs_path().read_bytes()


def assert_prefs_unchanged(manager, before):
    prefs, raw = before
    assert manager._prefs == prefs
    assert manager._prefs_path().read_bytes() == raw


def test_8000_window_accepts_actual_small_outbound_table(manager):
    engine = cache_engine(manager, "small")
    assert 2 * engine._static_overhead_tokens() < trigger_tokens(8_000)

    result = manager.set_compaction_context_window(engine.model, 8_000)

    assert result["ok"] is True
    assert result["validation"] == "measured"
    assert result["validated_engines"] == 1
    assert result["context_window_overrides"] == {engine.model: 8_000}


def test_8000_window_refuses_actual_large_table_without_mutation(manager):
    engine = cache_engine(manager, "large", registry=registry_with_schemas(24, 2_000))
    assert 2 * engine._static_overhead_tokens() > trigger_tokens(8_000)
    before = seed_prefs(manager)

    result = manager.set_compaction_context_window(engine.model, 8_000)

    assert result["ok"] is False
    assert result["validation"] == "measured"
    assert "actual outbound tools" in result["error"]
    assert_prefs_unchanged(manager, before)


def test_same_registry_uses_codemode_outbound_instead_of_eager_pool(manager):
    registry = registry_with_schemas(24, 2_000)
    eager = cache_engine(manager, "eager", model="test:eager", registry=registry)
    codemode = cache_engine(
        manager, "codemode", model="test:codemode", registry=registry, loading="codemode",
    )
    assert eager.registry is codemode.registry
    assert 2 * codemode._static_overhead_tokens() < trigger_tokens(8_000)
    assert 2 * eager._static_overhead_tokens() > trigger_tokens(8_000)

    assert manager.set_compaction_context_window(codemode.model, 8_000)["ok"] is True
    before = seed_prefs(manager)
    assert manager.set_compaction_context_window(eager.model, 8_000)["ok"] is False
    assert_prefs_unchanged(manager, before)


@pytest.mark.parametrize("knobs", [{"threshold_pct": 0.1}, {"cap_tokens": 10_000}, {"cap_tokens": 1}])
def test_global_knobs_validate_all_cached_engines_atomically(manager, knobs):
    small = cache_engine(manager, "first-small")
    large = cache_engine(
        manager, "second-large", model="test:other", registry=registry_with_schemas(24, 2_000),
    )
    before = seed_prefs(manager, context_window_overrides={small.model: 128_000, large.model: 128_000})
    manager.model = small.model  # A safe default must not hide an unsafe other session.
    assert 2 * small._static_overhead_tokens() < 10_000
    assert 2 * large._static_overhead_tokens() > 12_800

    result = manager.set_compaction_settings(model="test:summarizer", **knobs)

    assert result["ok"] is False
    assert_prefs_unchanged(manager, before)  # Includes the jointly requested model change.


def test_global_knobs_accept_small_table_without_global_16318_floor(manager):
    cache_engine(manager, "small")
    result = manager.set_compaction_settings(threshold_pct=0.1, cap_tokens=10_000)
    assert result["ok"] is True
    assert result["validation"] == "measured"
    assert result["validated_engines"] == 1
    assert result["threshold_pct"] == 0.1
    assert result["cap_tokens"] == 10_000


def test_window_override_checks_cap_when_cap_is_the_limiting_knob(manager):
    engine = cache_engine(manager, "large", registry=registry_with_schemas(24, 2_000))
    before = seed_prefs(manager, compaction_cap_tokens=10_000)
    assert trigger_tokens(128_000, cap_tokens=10_000) < 2 * engine._static_overhead_tokens()

    assert manager.set_compaction_context_window(engine.model, 128_000)["ok"] is False
    assert_prefs_unchanged(manager, before)


def test_override_ignores_unrelated_cached_model(manager, monkeypatch):
    small = cache_engine(manager, "small", model="test:target")
    other = cache_engine(manager, "other", model="test:unrelated")
    monkeypatch.setattr(other, "_static_overhead_tokens", lambda: pytest.fail("unrelated model measured"))
    result = manager.set_compaction_context_window(small.model, 8_000)
    assert result["ok"] is True
    assert result["validated_engines"] == 1


def test_clearing_override_validates_the_restored_model_window(manager, monkeypatch):
    from coworker.providers import matrix

    engine = cache_engine(manager, "large", registry=registry_with_schemas(24, 2_000))
    before = seed_prefs(manager, context_window_overrides={engine.model: 128_000})
    monkeypatch.setattr(matrix, "model_context_windows", lambda: {engine.model: 8_000})
    assert manager.set_compaction_context_window(engine.model, None)["ok"] is False
    assert_prefs_unchanged(manager, before)


def test_no_cached_engine_saves_unmeasured_without_creating_engine(manager, monkeypatch):
    monkeypatch.setattr(manager, "get_engine", lambda *a, **k: pytest.fail("created an engine"))
    window = manager.set_compaction_context_window("test:future", 8_000)
    global_knobs = manager.set_compaction_settings(threshold_pct=0.1, cap_tokens=10_000)
    for result in (window, global_knobs):
        assert result["ok"] is True
        assert result["validation"] == "unmeasured"
        assert result["validated_engines"] == 0
    assert manager._engines == {}
    before = seed_prefs(manager)
    assert manager.set_compaction_context_window("test:future", 50)["ok"] is False
    assert_prefs_unchanged(manager, before)


def test_no_matching_model_is_unmeasured_and_does_not_measure_other_engine(manager, monkeypatch):
    engine = cache_engine(manager, "other", model="test:other")
    monkeypatch.setattr(engine, "_static_overhead_tokens", lambda: pytest.fail("unrelated model measured"))
    result = manager.set_compaction_context_window("test:future", 8_000)
    assert result["ok"] is True
    assert result["validation"] == "unmeasured"
    assert result["validated_engines"] == 0


def test_failed_cached_measurement_refuses_without_prefs_changes(manager, monkeypatch):
    engine = cache_engine(manager, "small")
    before = seed_prefs(manager)

    def cannot_measure():
        raise RuntimeError("instrumentation unavailable")

    monkeypatch.setattr(engine, "_static_overhead_tokens", cannot_measure)
    result = manager.set_compaction_context_window(engine.model, 8_000)
    assert result["ok"] is False
    assert result["validation"] == "unmeasured"
    assert "instrumentation unavailable" not in result["error"]
    assert_prefs_unchanged(manager, before)
