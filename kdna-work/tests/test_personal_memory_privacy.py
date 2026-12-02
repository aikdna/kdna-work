"""Phase 2 — privacy red line + context-bloat tripwire."""

from __future__ import annotations

from coworker.memory import PersonalMemoryStore
from coworker.memory.personal_asset import TRIPWIRE_CHARS, format_memory_asset, memory_over_tripwire
from coworker.memory.privacy import PRIVACY_NAMESPACES, is_privacy_namespace, privacy_blocked


def test_privacy_namespace_match():
    assert is_privacy_namespace("kdna:me:preferences")
    assert is_privacy_namespace("kdna:memory-auto:abc")
    assert not is_privacy_namespace("kdna:lib:sales")
    assert not is_privacy_namespace("kdna:median:foo")  # prefix, not substring
    assert not is_privacy_namespace("") and not is_privacy_namespace(None)


def test_privacy_blocked_returns_refusal():
    r = privacy_blocked("kdna:me:preferences")
    assert r is not None and r["ok"] is False and "never leaves" in r["error"]
    assert privacy_blocked("kdna:lib:sales") is None


def test_privacy_namespaces_constant():
    assert "kdna:me:" in PRIVACY_NAMESPACES
    assert "kdna:memory-auto:" in PRIVACY_NAMESPACES


def test_tripwire_fires_over_threshold(tmp_path):
    store = PersonalMemoryStore(tmp_path / "mem")
    # 30 long axioms comfortably exceed 2000 chars of resident projection.
    for i in range(30):
        store.remember(
            f"第{i}条偏好：用户希望输出使用清晰的中文、避免术语、给出可执行步骤、"
            f"并且在每个结论后标注依据来源的完整上下文说明。"
        )
    store.commit()
    axioms = store.committed_axioms()
    assert memory_over_tripwire(axioms) is True
    assert len(format_memory_asset(axioms)) > TRIPWIRE_CHARS


def test_tripwire_quiet_under_threshold(tmp_path):
    store = PersonalMemoryStore(tmp_path / "mem")
    store.remember("用中文回复")
    store.commit()
    assert memory_over_tripwire(store.committed_axioms()) is False
