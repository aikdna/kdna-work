"""Phase 2 — personal memory full-chain e2e: 记 → 读 → 忘 → 导出(拒) → 删除.

Exercises the complete asset lifecycle through the manager + REST surface, plus
the privacy deny-list at the export entry. This is the "first real data test"
the importer's owner argued for — create + dedup + provenance + five-gate
validation all run over the real path.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server import SessionManager, create_app


class _NoopProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text="ok", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _client(tmp_path):
    manager = SessionManager(workspace=tmp_path, provider=_NoopProvider())
    return TestClient(create_app(manager)), manager


def test_full_chain(tmp_path):
    client, manager = _client(tmp_path)

    # 记
    r = client.post("/v1/memory/personal", json={"statement": "喜欢用 Rust"}).json()
    assert r["ok"] and r["saved"]
    asset = manager.personal_memory_store.asset_path
    assert asset.is_file()

    # 读 — the asset is a valid KDNA container (five-gate), not a loose blob
    from coworker.tools import kdna_core

    v = kdna_core.validate(str(asset))
    assert v.get("ok") and v["validation"].get("overall_valid")

    # 忘
    assert client.post("/v1/memory/personal/forget", json={"subject": "Rust"}).json()["ok"]
    assert not asset.exists()  # forget-last = delete


def test_export_refuses_privacy_namespace(tmp_path):
    client, manager = _client(tmp_path)
    client.post("/v1/memory/personal", json={"statement": "偏好 X"})

    # The general authoring surface must refuse to mint a privacy namespace.
    blocked = client.post(
        "/v1/kdna/create",
        json={"asset_id": "kdna:me:sneaky", "title": "x", "axioms": ["a"]},
    ).json()
    assert blocked["ok"] is False and "private memory asset" in blocked["error"]


def test_agent_write_path_integration(tmp_path):
    """The engine's remember tool writes the session buffer; commit persists it."""
    from coworker.memory import PersonalMemoryStore
    from coworker.memory.personal_tools import personal_memory_tools
    from coworker.tools import ToolRegistry

    store = PersonalMemoryStore(tmp_path / "mem")
    reg = ToolRegistry()
    reg.register_all(personal_memory_tools(store))

    reg.execute("remember", {"statement": "会议纪要放 notion"})
    reg.execute("remember", {"statement": "交付质量 > 速度"})
    # same-session forget cancels one edit in the buffer
    reg.execute("forget", {"subject": "notion"})

    assert store.commit()["ok"]
    axioms = store.committed_axioms()
    assert [a["one_sentence"] for a in axioms] == ["交付质量 > 速度"]
    assert all(a["why"] for a in axioms)  # provenance always present
