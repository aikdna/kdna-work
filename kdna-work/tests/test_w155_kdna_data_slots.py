"""第 155 件 · **我方四个数据位的只读投影**（接入备料那一件的产品侧落点）。

四个数据位各自独立（便于回滚与复核），每条都有**正向**与**负向/边界**：

1. **资产路径**（`kdna_injection.active_asset_meta()["path"]`）—— 只读投影激活账的 `active`；
2. **资产版本 ↔ 产物版本**（`manager._write_asset_reference()` 写的 `<task_id>-v<N>.asset-ref.json`）；
3. **条目级投影**（`active_asset_meta()["adopted"]`，逐条 section/index/digest）；
4. **保护状态进索引**（`kdna_library._entry()` 的 `protected` / `requires_decryption`）。

口径：**能投影就不写新状态**（1/3/4 都是投影；2 是"旁证"文件，失败即无副作用、绝不挡交付）。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from coworker.kdna_injection import active_asset_meta, adopted_items
from coworker.server.manager import _write_asset_reference
from coworker.tools.kdna_activation import KdnaActivationStore
from coworker.tools.kdna_library import KdnaLibrary

STANDIN = Path(__file__).resolve().parents[1] / "coworker" / "data" / "samples" / "kdna-whitepaper-1.0.2.zh-CN.kdna"


def _activate(workspace: Path) -> dict:
    if not STANDIN.is_file():
        pytest.skip(f"stand-in sample missing: {STANDIN}")
    result = KdnaActivationStore(workspace).activate(str(STANDIN), confirmed=True)
    assert result.get("ok"), result
    return result


# ── 数据位 1 ────────────────────────────────────────────────────────────────────────
def test_slot1_asset_path_is_a_projection_of_the_activation_ledger(tmp_path):
    _activate(tmp_path)
    meta = active_asset_meta(tmp_path)
    assert meta, "activation should produce a per-turn attribution record"
    assert meta["path"] == str(STANDIN.resolve())
    # 只读：它必须**就是**激活账里那条 `active`，不是另写的一份状态
    ledger = json.loads((tmp_path / ".coworker" / "kdna-activation.json").read_text(encoding="utf-8"))
    assert meta["path"] == ledger["active"]


def test_slot1_no_activation_means_no_meta(tmp_path):
    """负向：什么都没激活 ⇒ 没有 meta（而不是给一个空壳/猜测的路径）。"""
    assert active_asset_meta(tmp_path) is None


# ── 数据位 3 ────────────────────────────────────────────────────────────────────────
def test_slot3_adopted_items_carry_stable_coordinates(tmp_path):
    _activate(tmp_path)
    adopted = active_asset_meta(tmp_path)["adopted"]
    assert adopted, "the stand-in capsule renders items, so the projection must not be empty"
    for item in adopted:
        assert item["section"] in {"highest_question", "axioms", "boundaries", "patterns", "value_order", "judgments", "misuse", "exceptions"}
        assert isinstance(item["index"], int) and item["index"] >= 1
        assert len(item["digest"]) == 12
    # 同一条目两次读到的坐标必须一样（"稳定 key"这一半是我们能保证的）
    again = active_asset_meta(tmp_path)["adopted"]
    assert again == adopted


def test_slot3_projection_does_not_copy_the_item_text(tmp_path):
    """边界：投影**只给坐标不给正文**（正文已经在注入的 capsule 块里，别把它抄第二遍）。"""
    _activate(tmp_path)
    for item in active_asset_meta(tmp_path)["adopted"]:
        keys = set(item)
        assert {"section", "index", "digest"} <= keys
        assert keys <= {"section", "index", "digest", "judgment_id"}


def test_slot3_no_record_means_no_adopted():
    """负向：没有记录 ⇒ 空清单（不假装有一条）。"""
    assert adopted_items(None) == []
    assert adopted_items({}) == []


# ── 数据位 4 ────────────────────────────────────────────────────────────────────────
def test_slot4_protection_state_is_projected_into_the_index(tmp_path):
    library = KdnaLibrary(tmp_path / "library")
    result = library.install(str(STANDIN), source="local")
    assert result.get("ok"), result
    entry = result["entry"]
    assert entry["protected"] is False           # 公开样本：容器里 payload.encrypted == false
    assert entry["requires_decryption"] is False


def test_slot4_protected_container_is_projected_as_protected(tmp_path):
    """边界：manifest 自称加密（`payload.encrypted: true` / 某 profile 需解密）⇒ 索引必须反映出来。

    直接喂一份**合成 manifest**给 `_entry`（不去伪造一个加密容器——那会真的需要一个密钥）。
    """
    library = KdnaLibrary(tmp_path / "library2")
    src = tmp_path / "fake.kdna"
    src.write_bytes(b"x")
    entry = library._entry(  # noqa: SLF001 — 这条测的就是投影那一行
        manifest={
            "asset_id": "kdna:test:protected",
            "version": "1.0.0",
            "payload": {"encrypted": True},
            "load_contract": {"profiles": {"index": {"requires_decryption": False},
                                            "full": {"requires_decryption": True}}},
        },
        digest="0" * 64,
        src=src,
        dest_name="fake@1.0.0.kdna",
        source="local",
    )
    assert entry["protected"] is True
    assert entry["requires_decryption"] is True


# ── 数据位 2 ────────────────────────────────────────────────────────────────────────
def test_slot2_asset_reference_links_asset_version_to_artifact_version(tmp_path):
    _activate(tmp_path)
    artifact = tmp_path / ".project-artifacts" / "proj" / "taskA-v1.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("deliverable\n", encoding="utf-8")
    _write_asset_reference(artifact, tmp_path)
    ref = artifact.with_name("taskA-v1.asset-ref.json")
    assert ref.is_file()
    payload = json.loads(ref.read_text(encoding="utf-8"))
    assert payload["artifact"] == "taskA-v1.md"
    assert payload["artifact_sha256"] == hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert payload["asset_id"] and payload["asset_version"]      # 资产版本那一半
    assert payload["asset_path"] == str(STANDIN.resolve())
    # 既有产物枚举按 `*.md` 走 ⇒ 这个旁证**不会**被当成产物
    assert sorted(p.name for p in artifact.parent.glob("*.md")) == ["taskA-v1.md"]


def test_slot2_no_active_asset_writes_nothing(tmp_path):
    """负向：没有激活资产 ⇒ **什么都不写**（引用是旁证，绝不挡交付）。"""
    artifact = tmp_path / "taskB-v1.md"
    artifact.write_text("x", encoding="utf-8")
    _write_asset_reference(artifact, tmp_path)
    assert not (tmp_path / "taskB-v1.asset-ref.json").exists()


def test_slot2_unreadable_artifact_is_swallowed(tmp_path):
    """负向：产物读不到 ⇒ 吞掉异常、不抛（不能因为旁证写不出来就让交付失败）。"""
    _activate(tmp_path)
    missing = tmp_path / "nope-v1.md"
    _write_asset_reference(missing, tmp_path)      # must not raise
    assert not (tmp_path / "nope-v1.asset-ref.json").exists()
