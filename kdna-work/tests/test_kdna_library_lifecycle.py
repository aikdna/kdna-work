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
