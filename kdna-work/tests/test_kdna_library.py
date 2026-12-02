"""B2 — judgment library tests: pure .kdna + JSON index, Drive-syncable layout.

Covers: validated install (five gates), idempotency, version-collision refusal,
domain/keyword search ranking (incl. CJK substring), enable/disable, uninstall,
corrupt-index recovery via reindex, and layout purity (nothing but library.json
+ assets/*.kdna — what a Drive-class sync tool carries as-is).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from coworker.tools import kdna_core, kdna_native
from coworker.tools.kdna_library import ASSETS_DIR, INDEX_NAME, KdnaLibrary


def _make_asset(
    tmp_path: Path,
    asset_id: str,
    title: str,
    *,
    keywords: list[str],
    summary: str = "",
    version: str = "0.1.0",
    asset_type: str = "domain",
) -> str:
    out = tmp_path / f"src-{asset_id.replace(':', '.')}.kdna"
    res = kdna_core.create(
        asset_id=asset_id,
        title=title,
        version=version,
        asset_type=asset_type,
        axioms=[{"one_sentence": "测试公理", "full_statement": "测试公理的完整陈述。"}],
        highest_question="测试问题?",
        boundaries=["不做测试之外的事"],
        summary=summary,
        keywords=keywords,
        language="zh",
        out=str(out),
    )
    assert res.get("ok"), res
    return res["path"]


@pytest.fixture()
def lib(tmp_path):
    return KdnaLibrary(tmp_path / "library")


def test_install_indexes_manifest_metadata_and_copies_file(lib, tmp_path):
    src = _make_asset(
        tmp_path,
        "kdna:test:content-review",
        "内容评审判断",
        keywords=["评审", "content-review"],
        summary="评审内容的判断标准",
    )
    res = lib.install(src, source="unit-test")
    assert res["ok"] and not res["already_present"]
    entry = res["entry"]
    assert entry["asset_id"] == "kdna:test:content-review"
    assert entry["domain"] == "domain"
    assert entry["keywords"] == ["评审", "content-review"]
    assert entry["state"] == "enabled"
    # sanitized file name (no colons), under assets/
    files = list((lib.root / ASSETS_DIR).iterdir())
    assert len(files) == 1 and ":" not in files[0].name and files[0].suffix == ".kdna"
    # status agrees
    st = lib.status()
    assert st["index_health"] == "ok" and st["asset_count"] == 1


def test_install_refuses_invalid_asset(lib, tmp_path):
    garbage = tmp_path / "garbage.kdna"
    garbage.write_bytes(b"not a kdna container at all")
    res = lib.install(str(garbage))
    assert not res["ok"]
    assert "validation" in res["error"]
    assert lib.status()["asset_count"] in (0, None)


def test_task_catalog_requires_original_version_bytes_and_keeps_read_history(lib, tmp_path, monkeypatch):
    asset_id = "kdna:test:titles"
    original = lib.install(_make_asset(tmp_path, asset_id, "原来的名称", keywords=["阅读"]))["entry"]
    lib.install(_make_asset(tmp_path, asset_id, "新版名称", version="0.2.0", keywords=["阅读"]))
    version, digest = original["version"], original["asset_sha256"]
    identity = {"asset_id": asset_id, "asset_version": version}
    catalog = [{"judgment_id": "j1", "focus": "作者写下的问题"}]
    index = lib.index_path.read_bytes()
    opened = []
    result = {"ok": True, "asset": identity, "catalog": catalog,
              "envelope": {"digests": {"A": {"observed": digest}}}}

    def native_read(path, mode, budget, **kwargs):
        opened.append((Path(path), mode))
        return result

    monkeypatch.setattr(kdna_native, "read", native_read)
    assert not lib.native_read(asset_id, "0.2.0", catalog_asset_sha256=digest)["ok"]
    assert not lib.native_read(asset_id, catalog_asset_sha256=digest)["ok"]
    assert opened == []
    assert lib.native_read(asset_id, version, catalog_asset_sha256=digest) == {
        "ok": True, "asset": identity, "asset_sha256": digest, "catalog": catalog,
    }
    assert opened == [(lib.root / original["file"], "catalog")]
    assert lib.index_path.read_bytes() == index

    result["envelope"]["digests"]["A"]["observed"] = "sha256:" + "1" * 64
    assert lib.native_read(asset_id, version, catalog_asset_sha256=digest)["code"] == "KDNA_LIBRARY_FILE_CHANGED"
    assert lib.index_path.read_bytes() == index


def test_install_idempotent_for_identical_bytes(lib, tmp_path):
    src = _make_asset(tmp_path, "kdna:test:a", "A", keywords=["x"])
    assert lib.install(src)["ok"]
    again = lib.install(src)
    assert again["ok"] and again["already_present"]
    assert lib.status()["asset_count"] == 1


def test_install_refuses_version_collision(lib, tmp_path):
    src1 = _make_asset(tmp_path, "kdna:test:dup", "V1", keywords=["a"])
    assert lib.install(src1)["ok"]
    # same asset_id@version, different content
    src2 = _make_asset(tmp_path, "kdna:test:dup", "V1-changed", keywords=["b"])
    res = lib.install(src2)
    assert not res["ok"]
    assert "version collision" in res["error"]


def test_search_ranks_keyword_over_summary_and_filters_domain(lib, tmp_path):
    lib.install(_make_asset(tmp_path, "kdna:t:cr", "内容评审", keywords=["评审", "发布"], summary="内容发布把关"))
    lib.install(_make_asset(tmp_path, "kdna:t:code", "代码评审", keywords=["代码"], summary="评审代码质量", asset_type="style"))
    # keyword hit (评审 in keywords of both; 发布 only in the first)
    res = lib.search(q="发布")
    assert [r["asset_id"] for r in res] == ["kdna:t:cr"]
    # domain filter
    res = lib.search(q="评审", domain="style")
    assert [r["asset_id"] for r in res] == ["kdna:t:code"]
    # CJK substring without tokenization
    res = lib.search(q="内容评审")
    assert res and res[0]["asset_id"] == "kdna:t:cr"
    # no match → empty, not everything
    assert lib.search(q="完全不相关的查询") == []


def test_disable_hides_from_search_and_uninstall_removes(lib, tmp_path):
    src = _make_asset(tmp_path, "kdna:t:toggle", "T", keywords=["k"])
    lib.install(src)
    assert lib.set_state("kdna:t:toggle", "disabled")["ok"]
    assert lib.search(q="k") == []  # disabled hidden by default
    assert len(lib.assets(include_disabled=True)) == 1
    assert lib.set_state("kdna:t:toggle", "enabled")["ok"]
    assert len(lib.search(q="k")) == 1
    # uninstall removes file + entry
    assert lib.uninstall("kdna:t:toggle")["ok"]
    assert lib.status()["asset_count"] == 0
    assert list((lib.root / ASSETS_DIR).iterdir()) == []


def test_corrupt_index_recovers_via_reindex(lib, tmp_path):
    src = _make_asset(tmp_path, "kdna:t:recover", "R", keywords=["r"])
    lib.install(src)
    # corrupt the index the way a sync conflict might
    lib.index_path.write_text('{"broken": ', encoding="utf-8")
    assert lib.status()["index_health"] == "corrupt"
    assert lib.assets() == []  # unreadable index exposes nothing
    res = lib.reindex()
    assert res["ok"] and res["rebuilt"] == 1 and res["previous_index_health"] == "corrupt"
    assert lib.status()["index_health"] == "ok"
    assert lib.search(q="r")[0]["asset_id"] == "kdna:t:recover"


def test_reindex_preserves_state_from_readable_index(lib, tmp_path):
    src = _make_asset(tmp_path, "kdna:t:state", "S", keywords=["s"])
    lib.install(src)
    lib.set_state("kdna:t:state", "disabled")
    res = lib.reindex()
    assert res["ok"] and res["rebuilt"] == 1
    entry = lib.assets(include_disabled=True)[0]
    assert entry["state"] == "disabled"  # survived the rebuild


def test_layout_purity_nothing_but_index_and_assets(lib, tmp_path):
    for i in range(3):
        lib.install(_make_asset(tmp_path, f"kdna:t:p{i}", f"P{i}", keywords=[f"p{i}"]))
    lib.reindex()
    entries = set(p.name for p in lib.root.iterdir())
    assert entries == {INDEX_NAME, ASSETS_DIR}  # nothing else — Drive carries it as-is
    assert all(p.suffix == ".kdna" for p in (lib.root / ASSETS_DIR).iterdir())
    # index is plain parseable JSON (no binary, no lock files)
    data = json.loads(lib.index_path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 2 and len(data["assets"]) == 3


def test_recommend_returns_ranked_whole_library_results(lib, tmp_path):
    lib.install(_make_asset(tmp_path, "kdna:t:sec", "安全取舍", keywords=["安全", "权衡"], summary="安全与速度的取舍判断"))
    lib.install(_make_asset(tmp_path, "kdna:t:week", "周报格式", keywords=["周报"], summary="周报写作格式"))
    rec = lib.recommend("安全取舍怎么判断")
    assert rec["ok"] and rec["method"] == "keyword+usage"
    ids = [r["asset_id"] for r in rec["recommendations"]]
    assert ids and ids[0] == "kdna:t:sec"


# -- B7: quarantine marker on web-derived assets --------------------------------
def test_web_derived_asset_carries_quarantine(tmp_path, lib):
    src = _make_asset(tmp_path, "kdna:wq:1", "网页结论", keywords=["web"])
    # stamp the quarantine marker into the manifest via kdna_core.create
    import coworker.tools.kdna_core as kc

    out = tmp_path / "q.kdna"
    kc.create(
        asset_id="kdna:wq:1",
        title="网页结论",
        version="0.1.0",
        asset_type="domain",
        axioms=[{"one_sentence": "公理", "full_statement": "陈述。"}],
        highest_question="?",
        boundaries=[],
        summary="来自网页",
        keywords=["web"],
        out=out,
        quarantine={
            "reason": "unverified web content",
            "source_url": "https://x.example",
            "fetched_at": "2026-08-05T00:00:00Z",
        },
    )
    r = lib.install(str(out))
    assert r["ok"] is True
    entry = r["entry"]
    assert entry["quarantine"] == {
        "reason": "unverified web content",
        "source_url": "https://x.example",
        "fetched_at": "2026-08-05T00:00:00Z",
    }
    # discoverable through the library index
    found = next(e for e in lib.assets() if e["asset_id"] == "kdna:wq:1")
    assert found["quarantine"]["reason"] == "unverified web content"


def test_plain_asset_has_no_quarantine(tmp_path, lib):
    r = lib.install(_make_asset(tmp_path, "kdna:nq:1", "正常", keywords=["n"]))
    assert r["entry"].get("quarantine") is None


def test_native_read_refuses_a_changed_installed_file(lib, tmp_path, monkeypatch):
    """Same version, different bytes: refuse before the reader sees the file.

    The entry's recorded digest is the identity. A changed file must not be
    served, and must not write a read receipt (the negative control is that the
    unchanged file still reaches the reader, and the restored one does again).
    """
    from coworker.tools import kdna_library

    src = _make_asset(tmp_path, "kdna:test:changed", "Changed bytes", keywords=["x"])
    installed = lib.install(src)
    assert installed["ok"], installed
    entry = installed["entry"]
    path = lib.root / entry["file"]
    recorded = path.read_bytes()
    assert entry["sha256"].startswith("sha256:")

    calls = []
    monkeypatch.setattr(
        kdna_library._native, "read",
        lambda *args, **kwargs: calls.append(args) or {
            "ok": True, "channel": "read_envelope", "status": "catalog_only",
            "digests": {}, "receipt": {},
        },
    )

    unchanged = lib.native_read(entry["asset_id"], entry["version"])
    assert unchanged["ok"] is True
    assert len(calls) == 1

    path.write_bytes(recorded + b"\x00")
    changed = lib.native_read(entry["asset_id"], entry["version"])
    assert changed["ok"] is False
    assert changed["code"] == "KDNA_LIBRARY_FILE_CHANGED"
    assert changed["expected_sha256"] == entry["sha256"]
    assert changed["observed_sha256"] != entry["sha256"]
    assert len(calls) == 1, "a changed file must never reach the reader"

    path.write_bytes(recorded)
    restored = lib.native_read(entry["asset_id"], entry["version"])
    assert restored["ok"] is True
    assert len(calls) == 2
