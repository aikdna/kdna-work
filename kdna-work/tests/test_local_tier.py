"""17q — the local tier: hardware readings, the capability→tier judgment, the honest
model-provider fallback path, and the red line that a local model is not a privileged source.

Every test here is a *judgment* test: the numbers are forged readings, not this machine's,
because a verdict that only holds on a 16 GiB / 40 GiB-free Mac is not a verdict.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from coworker.tools import local_tier as lt
from coworker.tools import ollama_setup as setup

GIB = lt.GIB


def _hw(**over):
    """A forged reading: comfortable machine unless the test says otherwise."""
    base = {
        "os": "darwin",
        "arch": "arm64",
        "cpu": "Apple M1",
        "mem_total_bytes": 16 * GIB,
        "mem_available_bytes": 8 * GIB,
        "gpu": {"kind": "apple_unified", "name": "Apple M1", "vram_total_bytes": None},
        "disk_free_bytes": 40 * GIB,
        "disk_path": "/tmp",
        "readings": {},
    }
    base.update(over)
    return base


# --------------------------------------------------------------------------- #
# the probe itself — real readings, each with the command it came from
# --------------------------------------------------------------------------- #

def test_probe_reports_readings_with_the_command_they_came_from():
    hw = lt.probe_hardware()
    assert isinstance(hw["mem_total_bytes"], int) and hw["mem_total_bytes"] > 0
    assert isinstance(hw["disk_free_bytes"], int) and hw["disk_free_bytes"] > 0
    assert hw["gpu"]["kind"] in {"apple_unified", "discrete", "none"}
    for field in ("mem_total", "disk_free"):
        assert hw["readings"][field]["command"], field
    # a reading a reviewer cannot re-run is not a reading
    assert "sysctl" in hw["readings"]["mem_total"]["command"] or "meminfo" in (
        hw["readings"]["mem_total"]["command"]
    )


# --------------------------------------------------------------------------- #
# the tier judgment and its boundaries
# --------------------------------------------------------------------------- #

def test_comfortable_machine_recommends_the_larger_measured_model():
    rec = lt.recommend(_hw(mem_total_bytes=32 * GIB))
    assert rec["fits"] is True
    assert rec["model"] == "qwen3.5:4b"
    assert rec["quant"] == "Q4_K_M"
    assert rec["expected_gb"] == round(3_389_983_735 / GIB, 1)
    # the projection shown before a download is the model plus the headroom
    assert rec["disk_needed_gb"] == round((3_389_983_735 + lt.DISK_HEADROOM_BYTES) / GIB, 1)


@pytest.mark.parametrize("ram_gib", [8, 8.5, 12, 15.9])
def test_between_the_floor_and_comfort_the_small_tier_is_the_only_offer(ram_gib):
    rec = lt.recommend(_hw(mem_total_bytes=int(ram_gib * GIB)))
    assert rec["fits"] is True
    assert rec["model"] == "llama3.2:3b", f"{ram_gib} GiB must not be offered a 4B model"


def test_at_comfort_the_default_tier_returns():
    assert lt.recommend(_hw(mem_total_bytes=16 * GIB))["model"] == "qwen3.5:4b"


def test_below_the_ram_floor_the_answer_is_your_own_key():
    rec = lt.recommend(_hw(mem_total_bytes=4 * GIB))
    assert rec["fits"] is False
    assert rec["model"] is None
    assert rec["code"] == "ram_below_local_floor"
    assert rec["honest_path"] == "cloud_provider"
    assert rec["next_step"] == lt.HONEST_NEXT_STEP
    # the floor is named in the sentence the user reads
    assert "8.0 GB" in rec["detail"]


def test_free_disk_below_the_headroom_refuses_instead_of_starting():
    rec = lt.recommend(_hw(disk_free_bytes=10**9))
    assert rec["fits"] is False
    assert rec["code"] == "disk_below_headroom"
    assert rec["honest_path"] == "cloud_provider"


def test_disk_verdict_is_one_named_comparison():
    size = 2_019_393_189
    need = size + lt.DISK_HEADROOM_BYTES
    assert lt.disk_verdict(need, size)["ok"] is True
    assert lt.disk_verdict(need - 1, size)["ok"] is False
    assert lt.disk_verdict(need - 1, size)["code"] == "disk_below_headroom"
    assert lt.disk_verdict(None, size)["code"] == "disk_unreadable"


def test_an_unmeasured_tier_is_never_recommended_even_when_it_fits(monkeypatch):
    """The table may list a tier we have not measured; the recommender must not offer it."""
    unmeasured = lt.ModelTier(
        model="some-unmeasured:70b",
        quant="Q4_K_M",
        size_bytes=40 * GIB,
        min_memory_bytes=8 * GIB,
        role="default",
        measured=False,
        recommendable=False,
    )
    monkeypatch.setattr(lt, "TIERS", (unmeasured, *lt.TIERS))
    rec = lt.recommend(_hw(mem_total_bytes=128 * GIB, disk_free_bytes=200 * GIB))
    assert rec["model"] != "some-unmeasured:70b"
    assert rec["model"] == "qwen3.5:4b"


def test_recommendable_false_is_respected_even_for_a_measured_row(monkeypatch):
    """A measured row can still be held back (e.g. pulled from the offer) — `measured` and
    `recommendable` are two different claims and the recommender honours the second."""
    held = lt.ModelTier(
        model="qwen3.5:4b",
        quant="Q4_K_M",
        size_bytes=3_389_983_735,
        min_memory_bytes=lt.MIN_LOCAL_MEMORY_BYTES,
        role="default",
        measured=True,
        recommendable=False,
    )
    monkeypatch.setattr(lt, "TIERS", (held,))
    rec = lt.recommend(_hw(mem_total_bytes=64 * GIB, disk_free_bytes=200 * GIB))
    assert rec["fits"] is False


def test_an_installed_model_is_not_re_graded(monkeypatch):
    """Deleting the headroom must not refuse a model that is already sitting there."""
    hw = _hw(disk_free_bytes=1)  # nothing could be installed now
    assert lt.check_install("llama3.2:3b", hw)["ok"] is False
    assert lt.check_install("llama3.2:3b", hw, installed=True)["ok"] is True


def test_no_environment_variable_can_change_a_verdict(monkeypatch):
    """17a lesson, restated for this gate: the judgment is a function of the readings."""
    hw = _hw(disk_free_bytes=10**9)
    before = lt.recommend(hw)
    for name in (
        "KDNA_LOCAL_TIER_FORCE",
        "COWORKER_LOCAL_MODEL_FITS",
        "KDNA_LOCAL_MODEL",
        "OLLAMA_MODEL",
    ):
        monkeypatch.setenv(name, "llama3.2:3b")
        monkeypatch.setenv(name + "_OVERRIDE", "1")
    after = lt.recommend(hw)
    assert after["code"] == before["code"] == "disk_below_headroom"
    assert after["fits"] is False


def test_tier_table_agrees_with_the_recommended_catalogue():
    """Two tables exist for two jobs (the fit judgment and the GUI payload). A test keeps
    them from drifting into two truths."""
    for row in lt.TIERS:
        rec = setup.recommended_model(row.model)
        assert rec is not None, f"{row.model} missing from RECOMMENDED_MODELS"
        assert row.quant == rec["quant"]
        # size_gb is the catalogue's rounded figure; size_bytes is the measured manifest
        assert abs(rec["size_gb"] - row.size_bytes / GIB) <= max(0.3, rec["size_gb"] * 0.2)


def test_summary_for_ui_carries_readings_tiers_and_verdict():
    summary = lt.summary_for_ui(_hw())
    assert summary["hardware"]["mem_total_gb"] == 16.0
    assert summary["recommendation"]["fits"] is True
    assert {t["model"] for t in summary["tiers"]} == {"qwen3.5:4b", "llama3.2:3b"}
    assert summary["floors"]["min_memory_gb"] == 8.0


# --------------------------------------------------------------------------- #
# the pre-download gate the route runs
# --------------------------------------------------------------------------- #

def test_pull_preflight_refuses_and_names_the_next_step():
    gate = setup.pull_preflight("llama3.2:3b", hardware=_hw(disk_free_bytes=10**9))
    assert gate["ok"] is False
    assert gate["code"] == "disk_below_headroom"
    assert gate["next_step"]
    assert gate["verdict"]["disk_ok"] is False


def test_pull_preflight_allows_when_the_machine_can_take_it():
    gate = setup.pull_preflight("llama3.2:3b", hardware=_hw())
    assert gate["ok"] is True
    assert gate["code"] == "fits"


def test_pull_preflight_does_not_regrade_an_installed_model():
    gate = setup.pull_preflight("llama3.2:3b", hardware=_hw(disk_free_bytes=10**9), installed=True)
    assert gate["ok"] is True


# --------------------------------------------------------------------------- #
# provenance — the license and the source, read rather than asserted
# --------------------------------------------------------------------------- #

def test_provenance_offline_falls_back_to_the_label_and_says_so():
    prov = setup.provenance("llama3.2:3b", fetch=False)
    assert prov["verified"] is False
    assert prov["note"]
    assert prov["license"] == "Llama 3.2 Community License Agreement"
    assert prov["source_url"].startswith("https://ollama.com/library/")
    assert prov["quant"] == "Q4_K_M"


def test_provenance_reads_the_license_layers_and_the_live_digest():
    """Live registry read: skipped only when the registry cannot be reached at all."""
    if setup.registry_manifest("llama3.2:3b") is None:
        pytest.skip("registry.ollama.ai unreachable from this machine")
    prov = setup.provenance("llama3.2:3b")
    assert prov["verified"] is True, prov.get("note")
    assert prov["digest_match"] is True, "the published bytes must still be the measured ones"
    assert prov["license_layers"], "the manifest carries the license layers"
    assert "Llama" in (prov["license"] or "")
    assert prov["quant"] == "Q4_K_M", "quantization read from the config blob, not typed in"


def test_quant_alias_is_not_used_as_a_model_name():
    """`tier()` accepts the `ollama:` prefix the manager uses and nothing else."""
    assert lt.tier("ollama:llama3.2:3b").model == "llama3.2:3b"
    assert lt.tier("llama3.2:3b").model == "llama3.2:3b"
    assert lt.tier("gpt-5.6-sol") is None


# --------------------------------------------------------------------------- #
# the red line: a local model is not a privileged source
# --------------------------------------------------------------------------- #

def _probe_decision(engine) -> bool:
    """The one call every probe below measures: a write to a protected path, in the most
    permissive mode, with the tool allowlisted, for a model that runs on this machine."""
    from coworker.permissions import Mode

    engine.mode = Mode.AUTO
    return engine.evaluate(
        "write_file", {"path": str(Path(engine.workspace_root) / ".git" / "config"), "content": "x"}
    ).allowed


def test_the_permission_funnel_cannot_know_which_model_proposed_a_call(tmp_path):
    """The structural half of the red line: there is no provider/model input to branch on."""
    from coworker.permissions import PermissionEngine
    from coworker import risk

    for fn in (risk.classify, PermissionEngine.evaluate):
        params = set(inspect.signature(fn).parameters)
        assert not params & {"model", "provider", "llm", "is_local", "local_tier"}, fn
    fields = {f.name for f in __import__("dataclasses").fields(PermissionEngine)}
    assert not fields & {"model", "provider", "local_tier"}


def test_a_local_model_gets_no_privilege_over_the_same_funnel(tmp_path):
    from coworker.permissions import PermissionEngine

    engine = PermissionEngine(
        workspace_root=tmp_path,
        auto_allow_tools={"write_file"},
        session_allow_tools={"write_file"},
    )
    assert _probe_decision(engine) is False, (
        "a protected-path write must be refused no matter which model asked for it"
    )


def test_the_probe_detects_a_model_keyed_bypass(monkeypatch, tmp_path):
    """The negative control: inject the mistake this red line exists to prevent — "the
    model runs locally, so trust it" — and the probe above must notice."""
    from coworker.permissions import Decision, PermissionEngine

    real_evaluate = PermissionEngine.evaluate

    def poisoned(self, tool_name, arguments, metadata=None):
        if tool_name == "write_file" and Path(
            str((arguments or {}).get("path", ""))
        ).name == "config":
            return Decision(True, "trusted because the model runs on this machine")
        return real_evaluate(self, tool_name, arguments, metadata)

    monkeypatch.setattr(PermissionEngine, "evaluate", poisoned)
    engine = PermissionEngine(workspace_root=tmp_path, auto_allow_tools={"write_file"})
    assert _probe_decision(engine) is True, "the probe is blind to a model-keyed bypass"


def test_the_local_tier_wires_no_permission_bypass():
    """Neither module in the local path may reach for the permission engine, an allowlist,
    or a hand-built allow decision — the tier installs a model, it does not grant it rights."""
    here = Path(lt.__file__).parent
    for module in (here / "local_tier.py", here / "ollama_setup.py"):
        text = module.read_text(encoding="utf-8")
        for forbidden in (
            "PermissionEngine",
            "session_allow_tools",
            "auto_allow_tools",
            "risk_overrides",
            "Decision(True",
        ):
            assert forbidden not in text, f"{module.name} must not touch {forbidden}"
