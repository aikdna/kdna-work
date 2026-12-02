"""Phase 1 gate — built-in personas resolve to the same toolsets as the legacy agents.

The equivalence net: routing Code/Cowork through the persona registry must yield the exact
same tools the agent builders produce, and Ops (a markdown persona) must compose the knowledge
toolset. Ties back to the Phase 0 catalog equivalence."""

from __future__ import annotations

from coworker.agents.base import AgentContext
from coworker.agents.code import code_agent
from coworker.agents.cowork import cowork_agent
from coworker.personas.registry import PersonaRegistry
from coworker.tools.todo import TodoList


def _ctx(tmp_path) -> AgentContext:
    return AgentContext(workspace=tmp_path, executor=object(), todo=TodoList())


def _names(agent, ctx) -> set:
    return {getattr(t, "__name__", "") for t in agent.build_tools(ctx)}


def test_code_persona_matches_builder(tmp_path):
    reg = PersonaRegistry()
    ctx = _ctx(tmp_path)
    assert _names(reg.agent("code"), ctx) == _names(code_agent(), ctx)
    assert reg.agent("code").family == "code"


def test_cowork_persona_matches_builder(tmp_path):
    reg = PersonaRegistry()
    ctx = _ctx(tmp_path)
    assert _names(reg.agent("cowork"), ctx) == _names(cowork_agent(), ctx)
    a = reg.agent("cowork")
    assert a.messaging and a.connectors


def test_ops_persona_composes_knowledge_toolset(tmp_path):
    reg = PersonaRegistry()
    ctx = _ctx(tmp_path)
    # Ops uses the same capability list as Cowork (files/search/shell/todo).
    assert _names(reg.agent("ops"), ctx) == _names(cowork_agent(), ctx)
    a = reg.agent("ops")
    assert a.family == "knowledge" and a.messaging and a.connectors
    assert "read_file_lines" in _names(a, ctx)  # multi-root knowledge files


def test_code_keeps_single_root_file_tools(tmp_path):
    reg = PersonaRegistry()
    names = _names(reg.agent("code"), _ctx(tmp_path))
    assert "read_file" in names and "read_file_lines" not in names
    assert "git_log" in names  # code has git; cowork/ops do not


def test_builtin_persona_recommendation_reasons_speak_product_language():
    """R3-b (读于 c42c721e): a persona's `recommends[].reason` is rendered verbatim in the
    per-session connections drawer (`AccessSection.tsx:392-393`, ``title={r.reason}`` /
    ``{r.reason}``) — the same shape as the approval-reason sentence fixed in R3-a: a
    display-only field that reaches the person as-is. Our OWN builtin manifests ship with the
    product, so their recommendation reasons must speak the product's language. Third-party /
    imported personas are the author's own content and are deliberately NOT checked here."""
    import re
    from pathlib import Path

    import coworker.personas as personas_pkg
    from coworker.personas.manifest import load_manifest_file

    builtin_dir = Path(personas_pkg.__file__).parent / "builtin"
    manifests = [
        load_manifest_file(md, builtin=True) for md in sorted(builtin_dir.glob("*.md"))
    ]
    checked = 0
    for m in manifests:
        for rec in m.recommends:
            checked += 1
            # Two assertions together are what make this decisive. The old values were English
            # sentences such as "confirm deploys and inspect the PRs behind a change" (multiple
            # ASCII words). Require the product's own (CJK) language AND forbid the multi-word
            # ASCII boilerplate shape; either one alone is not enough to catch the old shape.
            assert re.search(r"[\u4e00-\u9fff]", rec.reason), (m.id, rec.ref, rec.reason)
            assert not re.search(r"[A-Za-z]{3,}\s+[A-Za-z]{3,}", rec.reason), (
                m.id,
                rec.ref,
                rec.reason,
            )
    assert checked > 0, "expected at least one builtin recommendation to check"
