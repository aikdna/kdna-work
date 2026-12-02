"""联动待命 — consumption-profile switch + old-asset fallback tests.

The protocol repo has NOT merged RFC-0020's minimal profile yet (checked
2026-08-04: newest RFC is 0019). These tests pin the reserved switch and the
fallback path so the post-merge flip is one line + a verify_authorized_load
rerun:

* the switch currently resolves to compact (pre-merge behavior unchanged);
* asking for a profile an asset's load_contract doesn't declare (e.g.
  ``minimal`` today) falls back instead of failing — the old-asset path;
* an explicit profile is always honored verbatim by activate().
"""

from __future__ import annotations

from pathlib import Path

from coworker.tools import kdna_core
from coworker.tools.kdna_activation import KdnaActivationStore

SAMPLE = (
    Path(__file__).resolve().parents[1]
    / "coworker"
    / "data"
    / "samples"
    / "judgment.kdna"
)


def test_switch_currently_resolves_to_compact():
    # Pre-merge: the preferred consumption profile IS compact.
    assert kdna_core.PREFERRED_CONSUMPTION_PROFILE == "compact"
    res = kdna_core.select_profile(str(SAMPLE))
    assert res["ok"] and res["profile"] == "compact"
    assert res["fell_back"] is False
    assert "compact" in res["available"]


def test_minimal_request_falls_back_on_pre_rfc_assets():
    # The post-merge flip asks every asset for "minimal"; assets built before
    # RFC-0020 don't declare it and must degrade to their default profile
    # (compact here) instead of failing.
    res = kdna_core.select_profile(str(SAMPLE), preferred="minimal")
    assert res["ok"]
    assert res["profile"] == "compact"
    assert res["preferred"] == "minimal"
    assert res["fell_back"] is True


def test_explicit_profile_honored_by_activate(tmp_path):
    store = KdnaActivationStore(tmp_path)
    res = store.activate(str(SAMPLE), profile="compact", confirmed=True)
    assert res["ok"], res
    assert res["activation"]["profile"] == "compact"


def test_omitted_profile_resolves_through_switch(tmp_path):
    store = KdnaActivationStore(tmp_path)
    res = store.activate(str(SAMPLE), confirmed=True)  # profile=None → switch
    assert res["ok"], res
    assert res["activation"]["profile"] == kdna_core.PREFERRED_CONSUMPTION_PROFILE
