"""Phase 2 — personal memory as a KDNA asset (write path unit tests).

Covers: session-batch commit, buffer cancellation, forget-last=delete, dedup
idempotency, why-provenance, version patch bump, and the resident block render.
"""

from __future__ import annotations

import pytest

from coworker.memory.personal_asset import (
    ASSET_FILE,
    ASSET_ID,
    INDEX_FULL_NEWEST,
    INDEX_THRESHOLD_CHARS,
    PersonalMemoryStore,
    format_memory_asset,
)


@pytest.fixture
def store(tmp_path):
    return PersonalMemoryStore(tmp_path / "mem")


# -- remember / commit ----------------------------------------------------------


def test_remember_commit_creates_valid_asset(store):
    assert store.remember("默认用中文回复")["ok"] is True
    res = store.commit()
    assert res["ok"] is True and res["created"] is True
    assert res["version"] == "0.1.0"
    assert (store.asset_path).is_file()
    assert store.committed_axioms()[0]["one_sentence"] == "默认用中文回复"


def test_commit_bumps_patch_once_per_session(store):
    store.remember("事实一")
    store.remember("事实二")
    res = store.commit()
    assert res["version"] == "0.1.0"
    assert res["axiom_count"] == 2  # two axioms, ONE version bump

    # second session
    store.remember("事实三")
    res2 = store.commit()
    assert res2["version"] == "0.1.1"  # patch bumped


def test_clean_buffer_commit_is_noop(store):
    res = store.commit()
    assert res["ok"] is True and res.get("unchanged") is True
    assert not store.asset_exists()  # empty → no asset (no memory ⟺ no asset)


def test_remember_dedups_on_one_sentence(store):
    store.remember("用中文回复")
    r = store.remember("用中文回复")
    assert r["already_present"] is True
    store.commit()
    assert len(store.committed_axioms()) == 1


# -- buffer cancellation --------------------------------------------------------


def test_remember_then_forget_cancels_in_buffer(store):
    store.remember("临时想法")
    store.forget("临时想法")
    res = store.commit()
    assert res.get("unchanged") is True  # fully cancelled → no version bump
    assert not store.asset_exists()


def test_forget_matches_full_statement(store):
    store.remember("喜欢咖啡", elaboration="工作到很晚时喜欢喝手冲咖啡")
    assert store.forget("手冲")["removed"] == 1


def test_forget_unknown_subject(store):
    assert store.forget("不存在")["ok"] is False


# -- forget-last = delete -------------------------------------------------------


def test_forget_last_axiom_deletes_asset(store):
    store.remember("唯一记忆")
    store.commit()
    assert store.asset_exists()
    store.forget("唯一记忆")
    res = store.commit()
    assert res["deleted"] is True
    assert not store.asset_exists()


def test_forget_last_with_multiple_keeps_asset(store):
    store.remember("事实一")
    store.remember("事实二")
    store.commit()
    store.forget("事实一")
    store.commit()
    assert store.asset_exists()
    assert [a["one_sentence"] for a in store.committed_axioms()] == ["事实二"]


# -- discard (volatile buffer) --------------------------------------------------


def test_discard_drops_pending_edits(store):
    store.remember("不该持久化的东西")
    store.discard()
    store.commit()
    assert not store.asset_exists()


# -- provenance / why -----------------------------------------------------------


def test_why_is_always_written(store):
    store.remember("偏好 X")
    store.commit()
    ax = store.committed_axioms()[0]
    assert ax["why"]  # non-empty provenance (Swift loader requires it)


def test_applies_when_preserved_for_workspace_scope(store):
    store.remember("项目特定偏好", applies_when=["workspace: /proj"])
    store.commit()
    ax = store.committed_axioms()[0]
    assert ax["applies_when"] == ["workspace: /proj"]


# -- resident block -------------------------------------------------------------


def test_format_memory_asset_includes_division_of_labor(store):
    store.remember("用中文回复")
    store.commit()
    block = format_memory_asset(store.committed_axioms())
    assert "Personal memory" in block
    assert ASSET_ID in block
    assert "用中文回复" in block
    assert "HOW you interact" in block  # §10.5 division-of-labor note


def test_format_memory_asset_empty(store):
    assert format_memory_asset([]) == ""


# -- index rendering (over-threshold → newest N full + one-line summaries) --------


def _long_axiom(i: int) -> dict:
    """One axiom whose full rendering is comfortably long (over-threshold driver)."""
    return {
        "one_sentence": f"偏好 {i}",
        "full_statement": f"FULLBODY-{i}-" + ("x" * 300),
        "applies_when": ["workspace: /proj"],
    }


def test_format_memory_asset_index_mode_when_over_threshold():
    axioms = [_long_axiom(i) for i in range(1, 61)]
    # The full_statement bodies alone exceed the flip threshold, so index mode
    # is the only rendering that stays bounded.
    total_body = sum(len(a["full_statement"]) for a in axioms)
    assert total_body > INDEX_THRESHOLD_CHARS

    block = format_memory_asset(axioms)

    # Flipped to index mode (not silently truncated): the fetch note is present.
    assert "kdna_catalog" in block
    assert "kdna_exact_selection" in block
    assert ASSET_ID in block
    assert "one-line summaries" in block

    # Newest INDEX_FULL_NEWEST (ids 51..60) stay in full…
    assert f"FULLBODY-{60}-" in block
    assert f"FULLBODY-{51}-" in block
    # …older ones collapse to their one_sentence line only.
    assert f"FULLBODY-{50}-" not in block
    assert f"FULLBODY-{1}-" not in block
    assert "50. 偏好 50" in block
    assert "1. 偏好 1" in block


def test_format_memory_asset_full_mode_under_threshold():
    axioms = [
        {"one_sentence": "偏好 A", "full_statement": "偏好 A 的完整说明"},
        {"one_sentence": "偏好 B", "full_statement": "偏好 B 的完整说明"},
    ]
    block = format_memory_asset(axioms)
    # No index note, no summary collapse — everything is injected in full.
    assert "kdna_catalog" not in block
    assert "kdna_exact_selection" not in block
    assert "one-line summaries" not in block
    assert "偏好 A 的完整说明" in block
    assert "偏好 B 的完整说明" in block


def test_index_mode_newest_count_is_capped_at_axiom_count():
    # Fewer axioms than INDEX_FULL_NEWEST → every axiom is still in full.
    axioms = [_long_axiom(i) for i in range(1, 4)]
    assert len(axioms) < INDEX_FULL_NEWEST
    block = format_memory_asset(axioms)
    assert f"FULLBODY-{3}-" in block
    assert f"FULLBODY-{1}-" in block


def test_full_content_retrievable_via_kdna_load_full_profile(store):
    from coworker.tools.kdna_core import load as kdna_load

    store.remember(
        "喜欢手冲咖啡",
        elaboration="工作到很晚时偏好手冲咖啡，水粉比一比十五",
        applies_when=["workspace: /proj"],
    )
    store.commit()

    # The index note points the model at kdna_load; the "full" profile is the
    # retrieval path that returns the complete statement (not just the summary).
    res = kdna_load(str(store.asset_path), profile="full")
    assert res["ok"] is True
    core = res["capsule"]["context"]["payload"]["core"]
    assert core["axioms"][0]["full_statement"] == "工作到很晚时偏好手冲咖啡，水粉比一比十五"


def test_committed_axioms_empty_when_no_asset(store):
    assert store.committed_axioms() == []
    assert store.committed_version() == "0.1.0"


# -- engine integration ---------------------------------------------------------


class _StubProvider:
    def complete(self, **kwargs):  # pragma: no cover - not invoked
        raise NotImplementedError

    def capabilities(self, model):  # pragma: no cover - not invoked
        raise NotImplementedError


def test_build_engine_injects_personal_memory(store):
    from coworker.agent import build_code_engine

    store.remember("always run black before committing")
    store.commit()

    engine = build_code_engine(
        workspace=store.asset_path.parent, provider=_StubProvider(),
        personal_memory_store=store,
    )
    try:
        assert {"remember", "forget"} <= set(engine.registry.names())
        assert engine.messages[0]["role"] == "system"
        assert "always run black" in engine.messages[0]["content"]
        # §10.5 division-of-labor note rides along
        assert "HOW you interact" in engine.messages[0]["content"]
    finally:
        engine.executor.close()


def test_personal_memory_tools_write_buffer(tmp_path):
    from coworker.memory.personal_tools import personal_memory_tools
    from coworker.tools import ToolRegistry

    store = PersonalMemoryStore(tmp_path / "mem")
    reg = ToolRegistry()
    reg.register_all(personal_memory_tools(store))
    assert {"remember", "forget"} <= set(reg.names())

    res = reg.execute("remember", {"statement": "deploys on Fridays are banned"})
    assert res["ok"] is True
    # not yet on disk — session buffer only, until commit
    assert not store.asset_exists()
    assert store.commit()["ok"] is True
    assert any(
        a["one_sentence"] == "deploys on Fridays are banned"
        for a in store.committed_axioms()
    )

