"""阶段 1 ② — the pinned-model resolution order (the one genuinely NEW semantic).

persona ``recommended_models`` is advice; the *pin* is the employee's. The order under test:

1. pin + provider configured                → pinned
2. pin + provider missing + strict          → FAIL CLOSED (never a silent swap)
3. pin + provider missing + global_default  → global default, flagged as a fallback
4. no pin                                   → global default → connected default → none

``resolve_model`` is pure: provider availability is injected, so no provider is ever called.
"""

from __future__ import annotations

from coworker.employees import Employee, EmployeeStore, resolve_model
from coworker.personas import PersonaRegistry


def _employee(**kw) -> Employee:
    base = {"id": "e", "name": "E", "persona": "ops"}
    return Employee(**{**base, **kw})


def test_pinned_model_wins_when_its_provider_is_configured():
    resolution = resolve_model(
        _employee(model="ollama:qwen3.5:4b"),
        global_default="openai:gpt-5.6-sol",
        connected_default="openai:gpt-5.6-sol",
        provider_available=lambda model: True,
    )
    assert resolution.ok and resolution.model == "ollama:qwen3.5:4b"
    assert resolution.source == "pinned" and resolution.pinned == "ollama:qwen3.5:4b"
    assert resolution.problems == []


def test_strict_pin_fails_closed_instead_of_silently_swapping_models():
    resolution = resolve_model(
        _employee(model="anthropic:claude-fable-5", model_fallback="strict"),
        global_default="openai:gpt-5.6-sol",  # available, and deliberately NOT used
        connected_default="openai:gpt-5.6-sol",
        provider_available=lambda model: model.startswith("openai"),
    )
    assert resolution.ok is False
    assert resolution.model == ""
    assert resolution.source == "pinned_unresolved"
    assert resolution.pinned == "anthropic:claude-fable-5"
    assert "is not usable" in resolution.problems[0]


def test_global_default_fallback_only_when_the_employee_opted_in():
    resolution = resolve_model(
        _employee(model="anthropic:claude-fable-5", model_fallback="global_default"),
        global_default="openai:gpt-5.6-sol",
        provider_available=lambda model: model.startswith("openai"),
    )
    assert resolution.ok and resolution.model == "openai:gpt-5.6-sol"
    assert resolution.source == "pinned_fallback_global_default"
    assert resolution.pinned == "anthropic:claude-fable-5"  # the substitution stays visible
    assert resolution.warnings and "fell back" in resolution.warnings[0]


def test_fallback_with_nothing_to_fall_back_to_is_still_a_loud_failure():
    resolution = resolve_model(
        _employee(model="anthropic:claude-fable-5", model_fallback="global_default"),
        provider_available=lambda model: False,
    )
    assert resolution.ok is False and resolution.model == ""
    assert len(resolution.problems) == 2


def test_unpinned_employee_falls_back_to_the_global_default():
    resolution = resolve_model(
        _employee(),
        global_default="openai:gpt-5.6-sol",
        connected_default="ollama:qwen3.5:4b",
    )
    assert resolution.model == "openai:gpt-5.6-sol" and resolution.source == "global_default"
    assert resolution.pinned == ""


def test_unpinned_uses_the_connected_default_when_no_global_default_exists():
    resolution = resolve_model(_employee(), connected_default="ollama:qwen3.5:4b")
    assert resolution.model == "ollama:qwen3.5:4b"
    assert resolution.source == "connected_default"


def test_nothing_configured_is_an_explicit_connect_guidance_failure():
    resolution = resolve_model(_employee())
    assert resolution.ok is False and resolution.model == ""
    assert resolution.source == "none"
    assert "connect a provider" in resolution.problems[0]


def test_persona_recommendation_is_never_applied(tmp_path):
    """The heart of the correction: a persona only *recommends*; the employee pins."""
    store = EmployeeStore(tmp_path / "employees.json",
                          personas=PersonaRegistry(state_path=tmp_path / "personas.json"))
    entry = store.persona_entry("ops")
    assert entry is not None and entry.manifest is not None
    assert entry.manifest.recommended_models, "ops must recommend something for this test"

    store.create({"id": "ops-desk", "name": "Ops Desk", "persona": "ops"})
    view = store.resolved("ops-desk", global_default="openai:gpt-5.6-sol")

    # The recommendation is *shown* (advisory) …
    assert view["recommended_models"] == list(entry.manifest.recommended_models)
    # … and the effective model is the global default, NOT the recommendation.
    assert view["model"]["model"] == "openai:gpt-5.6-sol"
    assert view["model"]["source"] == "global_default"


def test_resolved_view_labels_the_mode_and_tool_sources(tmp_path):
    store = EmployeeStore(tmp_path / "employees.json",
                          personas=PersonaRegistry(state_path=tmp_path / "personas.json"))
    store.create({"id": "ops-desk", "name": "Ops Desk", "persona": "ops"})
    view = store.resolved("ops-desk", global_default="openai:gpt-5.6-sol")
    # persona 'ops' declares a default permission mode → the view says where the value came from
    assert view["mode"]["source"] in ("persona", "default")
    assert view["tools"]["source"] == "persona"
    assert view["memory_namespace"] == "employee:ops-desk"

    store.update("ops-desk", {"permission_mode": "plan", "tools": ["files"]})
    narrowed = store.resolved("ops-desk", global_default="openai:gpt-5.6-sol")
    assert narrowed["mode"] == {"value": "plan", "source": "employee"}
    assert narrowed["tools"] == {"value": ["files"], "source": "employee(narrowed)"}
