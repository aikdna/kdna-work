"""W11 — judgment asset lifecycle + facet archiving (unit level).

Covers the approved decisions: lifecycle initial assignment (§1.1), official-asset
semantics (§1.2), usage signals + high-frequency promotion (§1.3), five-facet
archiving (§2), the 7-day one-shot idle default (§3.1), high-frequency float-up
(§3.2), and soul anti-auto-modification (§3).
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest

from coworker.tools import kdna_core
from coworker.tools.kdna_library import (
    ASSETS_DIR,
    HIGH_FREQ_USE_THRESHOLD,
    INDEX_NAME,
    KdnaLibrary,
    TRASH_DIR,
)


def _make_asset(tmp_path, asset_id, title, *, keywords, summary="", asset_type="domain"):
    out = tmp_path / f"src-{asset_id.replace(':', '.')}.kdna"
    kdna_core.create(
        asset_id=asset_id,
        title=title,
        version="0.1.0",
        asset_type=asset_type,
        axioms=[{"one_sentence": "测试公理", "full_statement": "测试公理的完整陈述。"}],
        highest_question="测试问题?",
        boundaries=["不做测试之外的事"],
        summary=summary,
        keywords=keywords,
        out=out,
    )
    return str(out)


@pytest.fixture
def lib(tmp_path):
    return KdnaLibrary(tmp_path / "library")


# -- §1.1 lifecycle assignment ------------------------------------------------
def test_install_defaults_to_user(lib, tmp_path):
    r = lib.install(_make_asset(tmp_path, "kdna:w:a", "A", keywords=["a"]))
    assert r["ok"] and r["entry"]["lifecycle"] == "user"
    assert r["entry"]["soul"] is False
    assert r["entry"]["usage"] == {"last_used": None, "use_count": 0}
    assert r["entry"]["provenance"] == {}


def test_explicit_one_shot_and_soul(lib, tmp_path):
    one = lib.install(
        _make_asset(tmp_path, "kdna:w:os", "OS", keywords=["os"]),
        lifecycle="one-shot",
    )
    assert one["ok"] and one["entry"]["lifecycle"] == "one-shot"
    soul = lib.install(
        _make_asset(tmp_path, "kdna:w:soul", "SOUL", keywords=["soul"]),
        lifecycle="soul",
    )
    assert soul["ok"] and soul["entry"]["lifecycle"] == "soul"
    assert soul["entry"]["soul"] is True


def test_invalid_lifecycle_rejected(lib, tmp_path):
    r = lib.install(
        _make_asset(tmp_path, "kdna:w:bad", "BAD", keywords=["bad"]),
        lifecycle="made-up",
    )
    assert r["ok"] is False


def test_memory_auto_requires_context_ref(lib, tmp_path):
    no_ref = lib.install(
        _make_asset(tmp_path, "kdna:w:m1", "M1", keywords=["m1"]),
        lifecycle="memory-auto",
    )
    assert no_ref["ok"] is False
    assert "context_ref" in no_ref["error"]
    with_ref = lib.install(
        _make_asset(tmp_path, "kdna:w:m2", "M2", keywords=["m2"]),
        lifecycle="memory-auto",
        provenance={"kind": "memory", "context_ref": "session:abc"},
    )
    assert with_ref["ok"] and with_ref["entry"]["lifecycle"] == "memory-auto"
    assert with_ref["entry"]["provenance"]["context_ref"] == "session:abc"


def test_machine_cannot_guess_explicit_only(lib, tmp_path):
    # a user install WITHOUT declaring one-shot/soul must never become one
    r = lib.install(_make_asset(tmp_path, "kdna:w:imp", "IMP", keywords=["imp"]))
    assert r["entry"]["lifecycle"] == "user"


# -- §1.3 usage signals + promotion -------------------------------------------
def test_touch_usage_and_high_frequency_promotion(lib, tmp_path):
    r = lib.install(_make_asset(tmp_path, "kdna:w:u1", "U1", keywords=["u1"]))
    aid = r["entry"]["asset_id"]
    for _ in range(HIGH_FREQ_USE_THRESHOLD):
        t = lib.touch_usage(aid)
        assert t["ok"]
    entry = lib.assets()[0]
    assert entry["lifecycle"] == "high-frequency"
    assert entry["usage"]["use_count"] == HIGH_FREQ_USE_THRESHOLD
    assert entry["usage"]["last_used"] is not None
    # lifecycle upgraded only — source/content untouched
    assert entry["source"] == "local"


def test_soul_usage_never_auto_promotes(lib, tmp_path):
    r = lib.install(
        _make_asset(tmp_path, "kdna:w:s2", "S2", keywords=["s2"]),
        lifecycle="soul",
    )
    aid = r["entry"]["asset_id"]
    for _ in range(HIGH_FREQ_USE_THRESHOLD + 2):
        lib.touch_usage(aid)
    entry = lib.assets()[0]
    assert entry["lifecycle"] == "soul"  # no auto-change
    assert entry["usage"]["use_count"] == HIGH_FREQ_USE_THRESHOLD + 2


# -- §2 facets ----------------------------------------------------------------
def test_five_facet_correctness(lib, tmp_path):
    lib.install(_make_asset(tmp_path, "kdna:f:rev", "评审", keywords=["rev"], asset_type="code-review"))
    lib.install(_make_asset(tmp_path, "kdna:f:mem", "记忆", keywords=["mem"], asset_type="content"), lifecycle="memory-auto",
                provenance={"kind": "memory", "context_ref": "s:x"})
    lib.install(_make_asset(tmp_path, "kdna:f:soul", "灵魂", keywords=["soul"], asset_type="core"), lifecycle="soul")
    lib.install(_make_asset(tmp_path, "kdna:f:oneshot", "一次", keywords=["one"], asset_type="email-triage"), lifecycle="one-shot")
    lib.install(_make_asset(tmp_path, "kdna:f:user", "用户", keywords=["usr"], asset_type="weekly-report"))
    # give one a usage count so the frequency facet ranks it
    lib.touch_usage("kdna:f:user")
    lib.touch_usage("kdna:f:user")

    f = lib.facets()
    assert f["ok"]
    assert set(f["facets"]["domain"]) == {"code-review", "content", "core", "email-triage", "weekly-report"}
    assert f["facets"]["time"]  # all added today → "today" bucket holds all five
    assert len(f["facets"]["time"]["today"]) == 5
    assert len(f["facets"]["source"]["local"]) == 5
    assert [e["asset_id"] for e in f["facets"]["soul"]] == ["kdna:f:soul"]
    # frequency: highest use_count first
    assert f["facets"]["frequency"][0]["asset_id"] == "kdna:f:user"
    # per-facet query returns the same members
    dom = lib.facets("domain")
    assert dom["ok"] and dom["facet_data"]["code-review"][0]["asset_id"] == "kdna:f:rev"


def test_time_bucket_older(lib, tmp_path):
    lib.install(_make_asset(tmp_path, "kdna:t:old", "OLD", keywords=["old"]))
    # backdate added_at to 40 days ago
    lib.set_state("kdna:t:old", "enabled")
    with open(lib.index_path, "r", encoding="utf-8") as fh:
        data = __import__("json").load(fh)
    for e in data["assets"]:
        if e["asset_id"] == "kdna:t:old":
            e["added_at"] = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    __import__("json").dump(data, open(lib.index_path, "w", encoding="utf-8"))
    f = lib.facets("time")
    assert f["facet_data"]["older"][0]["asset_id"] == "kdna:t:old"


# -- §3.1 one-shot idle → to-clean; clean/restore recoverable -----------------
def test_to_clean_idle_default_seven_days(lib, tmp_path, monkeypatch):
    monkeypatch.delenv("COWORKER_LIBRARY_ONESHOT_IDLE_DAYS", raising=False)
    lib.install(_make_asset(tmp_path, "kdna:c:os", "OS", keywords=["os"]), lifecycle="one-shot")
    lib.install(_make_asset(tmp_path, "kdna:c:user", "USER", keywords=["u"]))
    assert lib.to_clean()["to_clean"] == []  # freshly added → not idle yet
    # backdate the one-shot's added_at beyond the 7-day default
    import json as _json
    data = _json.loads(lib.index_path.read_text(encoding="utf-8"))
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    for e in data["assets"]:
        if e["asset_id"] == "kdna:c:os":
            e["added_at"] = old
    lib._write_index(data)
    aged = lib.to_clean()["to_clean"]
    assert [e["asset_id"] for e in aged] == ["kdna:c:os"]
    assert lib.to_clean()["idle_days"] == 7


def test_idle_days_configurable_env(lib, tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_LIBRARY_ONESHOT_IDLE_DAYS", "1")
    assert lib.idle_days() == 1


def test_clean_restore_and_reindex_rebuild(lib, tmp_path):
    one = lib.install(_make_asset(tmp_path, "kdna:cr:os", "OS", keywords=["os"]), lifecycle="one-shot")
    aid = one["entry"]["asset_id"]
    not_oneshot = lib.install(_make_asset(tmp_path, "kdna:cr:u", "U", keywords=["u"]))
    assert lib.clean(not_oneshot["entry"]["asset_id"])["ok"] is False  # type discipline
    assert lib.clean(aid)["ok"] is True
    entry = lib.assets()[0]
    assert entry["state"] == "cleaned"
    assert entry["file"].startswith(f"{TRASH_DIR}/")
    assert (lib.root / TRASH_DIR).is_dir()  # trash created only on clean
    assert (lib.root / entry["file"]).is_file()  # file physically in trash
    # to-clean facet still lists it (visible, not silently deleted)
    assert any(e["asset_id"] == aid for e in lib.assets())

    # restore → back in the main library
    assert lib.restore(aid)["ok"] is True
    entry = lib.assets()[0]
    assert entry["state"] == "enabled" and entry["cleaned_at"] is None
    assert entry["file"].startswith(f"{ASSETS_DIR}/")
    assert (lib.root / entry["file"]).is_file()

    # clean again → reindex rebuilds from .trash → still recoverable
    assert lib.clean(aid)["ok"] is True
    r = lib.reindex()
    assert r["ok"] and r["rebuilt"] == 2
    cleaned = [e for e in lib.assets() if e["asset_id"] == aid][0]
    assert cleaned["state"] == "cleaned"
    assert lib.restore(aid)["ok"] is True
    assert lib.assets()[0]["state"] == "enabled"


# -- §3 soul anti-auto-modification -------------------------------------------
def test_soul_protects_from_automation(lib, tmp_path):
    soul = lib.install(_make_asset(tmp_path, "kdna:sg:s", "S", keywords=["s"]), lifecycle="soul")
    aid = soul["entry"]["asset_id"]
    # automation must not clean a soul asset
    assert lib.clean(aid, actor="automation")["ok"] is False
    assert "soul" in lib.clean(aid, actor="automation")["error"].lower()
    # automation must not change its lifecycle
    assert lib.set_lifecycle(aid, "one-shot", actor="automation")["ok"] is False
    # the asset is untouched
    assert lib.assets()[0]["lifecycle"] == "soul"
    assert lib.assets()[0]["state"] == "enabled"


def test_soul_lifecycle_change_needs_user_and_confirmation(lib, tmp_path):
    soul = lib.install(_make_asset(tmp_path, "kdna:sg:u", "S", keywords=["s"]), lifecycle="soul")
    aid = soul["entry"]["asset_id"]
    # soul requires explicit confirmation even from the user
    assert lib.set_lifecycle(aid, "one-shot", confirm_soul=False)["ok"] is False
    assert lib.set_lifecycle(aid, "one-shot", confirm_soul=True)["ok"] is True
    assert lib.assets()[0]["lifecycle"] == "one-shot"
    assert lib.assets()[0]["soul"] is False


# -- §3.2 high-frequency float-up ---------------------------------------------
def test_high_frequency_boosts_recommend_rank(lib, tmp_path):
    lib.install(_make_asset(tmp_path, "kdna:hf:a", "安全取舍甲", keywords=["安全"], summary="安全取舍标准"))
    r = lib.install(_make_asset(tmp_path, "kdna:hf:b", "安全取舍乙", keywords=["安全"], summary="安全取舍标准"))
    # promote b to high-frequency via usage
    aid = r["entry"]["asset_id"]
    for _ in range(HIGH_FREQ_USE_THRESHOLD):
        lib.touch_usage(aid)
    rec = lib.recommend("安全取舍")
    ids = [x["asset_id"] for x in rec["recommendations"]]
    # both match; the high-frequency one floats above the tie-broken peer
    assert ids[0] == aid
    assert rec["method"] == "keyword+usage"


# --------------------------------------------------------------------------- #
# Metadata extraction, protected uninstall, encyclopedia, catalog, watcher
# --------------------------------------------------------------------------- #


def test_entry_extracts_real_060_domain_keywords_summary_uid_and_digest_c(lib):
    """Installing a real 0.6.0 container extracts semantic domain/keywords/summary/uid/digest_c
    instead of literal 'domain' and empty keywords."""
    from pathlib import Path

    whitepaper = (
        Path(__file__).resolve().parents[1]
        / "coworker"
        / "data"
        / "samples"
        / "kdna-whitepaper-2.1.0.zh-CN.kdna"
    )
    assert whitepaper.is_file()
    res = lib.install(str(whitepaper), source="official-bundled")
    assert res["ok"] is True, res
    entry = res["entry"]
    assert entry["asset_id"] == "asset:kdna-whitepaper"
    assert entry["domain"] != "domain"
    assert isinstance(entry["keywords"], list) and len(entry["keywords"]) > 0
    assert isinstance(entry["summary"], str) and len(entry["summary"]) > 0
    assert entry.get("asset_uid")
    assert entry.get("digest_c")


def test_protected_asset_uninstall_confirm_flag_and_atomic_keychain_cleanup(tmp_path, monkeypatch):
    """Protected assets refuse uninstall by default (403), and with confirm_protected=true
    atomically delete Keychain entries, index record, and file."""
    from fastapi.testclient import TestClient
    from coworker.server import SessionManager, create_app
    from coworker.tools.kdna_library import KdnaLibrary

    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = KdnaLibrary(tmp_path / "lib")
    src = _make_asset(tmp_path, "kdna:personal:secret-1", "Secret", keywords=["secret"])
    installed = lib.install(src, source="local")
    assert installed["ok"] is True
    # Mark indexed entry protected with explicit Keychain slot metadata.
    with lib._lock:
        data, _ = lib._read_index()
        data["assets"][0]["protected"] = True
        data["assets"][0]["requires_decryption"] = True
        data["assets"][0]["protection"] = {
            "key_ref": {"service": "kdna.work.protection", "account": "kdna:personal:secret-1@0.1.0:slot0"},
            "slots": [{"index": 0}],
        }
        lib._write_index(data)

    deleted_keys: list[tuple[str, str]] = []

    class _FakeKeyStore:
        def delete(self, service: str, account: str) -> None:
            deleted_keys.append((service, account))

    manager = SessionManager(data_dir=state)
    manager._kdna_library = lib
    emitted: list[dict] = []
    manager.notify_library_changed = lambda detail=None: emitted.append(detail or {})

    app = create_app(manager)
    client = TestClient(app)

    # Without confirm_protected -> 403 KDNA_PROTECTION_UNINSTALL_REFUSED, file intact.
    refused = client.delete("/v1/library/assets/kdna:personal:secret-1/0.1.0")
    assert refused.status_code == 403
    assert refused.json()["code"] == "KDNA_PROTECTION_UNINSTALL_REFUSED"
    assert len(lib.assets(include_disabled=True, include_hidden=True)) == 1

    # Direct library uninstall with confirm_protected=True + custom key_cleaner removes Keychain & file.
    ok_res = lib.uninstall(
        "kdna:personal:secret-1",
        "0.1.0",
        confirm_protected=True,
        key_cleaner=lambda entry: (deleted_keys.append(("svc", entry["asset_id"])), {"ok": True, "deleted": 1})[1],
    )
    assert ok_res["ok"] is True
    assert deleted_keys == [("svc", "kdna:personal:secret-1")]
    assert lib.assets(include_disabled=True, include_hidden=True) == []

    # Re-seed protected entry and verify HTTP DELETE ?confirm_protected=true route end-to-end.
    installed2 = lib.install(src, source="local")
    assert installed2["ok"] is True
    with lib._lock:
        data, _ = lib._read_index()
        data["assets"][0]["protected"] = True
        data["assets"][0]["requires_decryption"] = True
        data["assets"][0]["protection"] = {
            "key_ref": {"service": "kdna.work.protection", "account": "kdna:personal:secret-1@0.1.0:slot0"},
            "slots": [{"index": 0}],
        }
        lib._write_index(data)
    from coworker.tools import kdna_protection
    monkeypatch.setattr(kdna_protection, "KeyringKeyStore", lambda: _FakeKeyStore())
    deleted_keys.clear()
    confirmed = client.delete("/v1/library/assets/kdna:personal:secret-1/0.1.0?confirm_protected=true")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["ok"] is True
    assert ("kdna.work.protection", "kdna:personal:secret-1@0.1.0:slot0") in deleted_keys
    assert lib.assets(include_disabled=True, include_hidden=True) == []
    assert any(e.get("reason") == "uninstall" for e in emitted)


def test_encyclopedia_sample_and_catalog_routes_offline_and_verified(tmp_path, monkeypatch):
    """Encyclopedia serves bilingual Whitepaper 1.0.2 offline with SHA-256 verification;
    /v1/kdna/sample no longer falls back to legacy 0.1.0; /v1/library/catalog enforces
    kdna.library.catalog/2.0.0, urls.domestic=None, catalog-cache.json, and SHA-256 download."""
    import hashlib
    import json
    from fastapi.testclient import TestClient
    from coworker.server import SessionManager, create_app
    from coworker.server import library_routes
    from coworker.tools.kdna_library import KdnaLibrary

    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    lib = KdnaLibrary(tmp_path / "lib")
    manager = SessionManager(data_dir=state)
    manager._kdna_library = lib
    client = TestClient(create_app(manager))

    # 1. Built-in bilingual encyclopedia metadata & raw bytes (offline, zero login).
    enc = client.get("/v1/library/encyclopedia")
    assert enc.status_code == 200
    enc_body = enc.json()
    assert enc_body["ok"] is True
    assert enc_body["version"] == "2.1.0"
    assert enc_body["judgmentCount"] == 40
    assert len(enc_body["variants"]) == 2
    assert len(enc_body["samples"]) == 2
    for lang_code in ("zh-CN", "en"):
        ed = enc_body["editions"][lang_code]
        assert ed["version"] == "2.1.0"
        assert ed["judgmentCount"] == 40
        assert ed["available"] is True
        assert ed["verified"] is True
        raw_resp = client.get(f"/v1/library/encyclopedia/raw-bytes?lang={lang_code}")
        assert raw_resp.status_code == 200
        digest = hashlib.sha256(raw_resp.content).hexdigest()
        assert digest == ed["sha256"]
        assert raw_resp.headers.get("X-KDNA-SHA256") == f"sha256:{digest}"

    # 2. /v1/kdna/sample serves bundled Whitepaper 2.1.0 (not retired 0.1.0 judgment.kdna).
    sample = client.get("/v1/kdna/sample")
    assert sample.status_code == 200
    sample_body = sample.json()
    assert sample_body["ok"] is True
    assert sample_body["version"] == "2.1.0"
    assert "kdna-whitepaper" in str(sample_body.get("name") or sample_body.get("filename") or "")

    # 3. /v1/library/catalog bundled-first (zero network calls) with Built-in Starter Boundary urls.domestic=None.
    def _no_network(*_args, **_kwargs):
        raise AssertionError("network must not be called without ?refresh=1")

    monkeypatch.setattr(library_routes, "_fetch_remote_catalog_once", _no_network)
    cat = client.get("/v1/library/catalog")
    assert cat.status_code == 200
    cat_body = cat.json()
    assert cat_body["ok"] is True
    assert cat_body["schema"] == "kdna.library.catalog/2.0.0"
    assert cat_body["source"] == "bundled"
    assert cat_body["refreshed"] is False
    assert len(cat_body["works"]) >= 3
    assert len(cat_body["items"]) == len(cat_body["works"])
    assert cat_body["assets"] == cat_body["items"]
    for work in cat_body["works"]:
        for ed in work["editions"].values():
            assert ed["urls"]["domestic"] is None
    wp_work = next(w for w in cat_body["works"] if w["workSlug"] == "kdna-whitepaper")
    assert wp_work["version"] == "2.1.0"
    assert wp_work["judgmentCount"] == 40
    assert wp_work["editions"]["zh-CN"]["urls"]["overseas"].startswith("https://dl.aikdna.com/whitepaper/2.1.0/")
    assert wp_work["editions"]["zh-CN"]["urls"]["fallback"].startswith("https://github.com/aikdna/kdna-assets/releases/download/kdna-whitepaper-2.1.0/")

    # 4. Explicit ?refresh=1 writes atomically to catalog-cache.json (never a versioned cache filename).
    remote_doc = library_routes._bundled_catalog_document()
    remote_doc["updatedAt"] = "2026-12-03T00:00:00Z"
    monkeypatch.setattr(library_routes, "_fetch_remote_catalog_once", lambda *_a, **_kw: remote_doc)
    refreshed = client.get("/v1/library/catalog?refresh=1")
    assert refreshed.status_code == 200
    assert refreshed.json()["source"] == "remote"
    assert refreshed.json()["refreshed"] is True
    cache_dir = state / "library"
    assert (cache_dir / "catalog-cache.json").is_file()
    assert not any("-v" in p.name for p in cache_dir.iterdir())

    # 5. Offline catalog install of bundled Whitepaper via slug/asset_id.
    dl_wp = client.post(
        "/v1/library/catalog/download",
        json={"asset_id": "asset:kdna-whitepaper", "slug": "kdna-whitepaper", "lang": "zh-CN"},
    )
    assert dl_wp.status_code == 200, dl_wp.text
    assert dl_wp.json()["ok"] is True
    assert dl_wp.json()["entry"]["asset_id"] == "asset:kdna-whitepaper"

    # 6. Catalog exemplar download rejects tampered bytes with HTTP 409 KDNA_CATALOG_DIGEST_MISMATCH.
    monkeypatch.setattr(
        library_routes,
        "_download_verified_kdna_bytes",
        lambda _urls, _sha: (None, "KDNA_CATALOG_DIGEST_MISMATCH"),
    )
    tampered = client.post(
        "/v1/library/catalog/download",
        json={"slug": "human-writing-system", "lang": "zh-CN"},
    )
    assert tampered.status_code == 409
    assert tampered.json()["code"] == "KDNA_CATALOG_DIGEST_MISMATCH"


def test_library_assets_watcher_ignores_tmp_and_reindexes_external_drop(tmp_path):
    """LibraryAssetsWatcher ignores .tmp files and self-writes, and reindexes external .kdna drops."""
    import shutil
    from coworker.tools.kdna_library import KdnaLibrary, LibraryAssetsWatcher

    lib = KdnaLibrary(tmp_path / "watch-lib")
    lib._ensure_layout()
    src = _make_asset(tmp_path, "kdna:watch:drop", "Dropped Asset", keywords=["watch"])
    events: list[dict] = []

    watcher = LibraryAssetsWatcher(lib, on_change=lambda detail: events.append(detail), debounce_seconds=0.05)
    # 1. Self-write suppression ignores files installed through KdnaLibrary.install.
    lib._mark_self_write("self-written.kdna")
    assert lib.is_recent_self_write("self-written.kdna") is True
    assert lib.is_recent_self_write("other-file.kdna") is False

    # 2. .tmp file in assets/ is ignored and does not trigger reindex.
    tmp_file = lib.assets_dir / ".partial.kdna.tmp"
    tmp_file.write_bytes(b"partial")
    watcher._snapshot = watcher._take_snapshot()
    assert ".partial.kdna.tmp" not in watcher._snapshot

    # 3. External drop into assets/ triggers automatic reindex + on_change notification.
    dest = lib.assets_dir / "external-drop.kdna"
    shutil.copy2(src, dest)
    changed = watcher.process_once()
    assert isinstance(changed, dict)
    assert "external-drop.kdna" in changed.get("added", [])
    assert any(e["asset_id"] == "kdna:watch:drop" for e in lib.assets(include_disabled=True, include_hidden=True))
    assert len(events) == 1
    assert "external-drop.kdna" in events[0].get("added", [])
