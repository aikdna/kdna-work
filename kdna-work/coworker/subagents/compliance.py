"""C2 — judgment compliance (L2): capsule injection + deviation gate.

Wave 10 §3.2: a subagent bound to ``judgment_compliance`` assets gets their
Runtime Capsules injected with a contract line — decisions must follow the
judgment, and any deviation from an axiom/boundary must CITE the entry. The
deviation check is two-gated:

* **Format gate** (here, deterministic — no LLM judge, J-Bench lesson): a
  bound subagent whose report lacks the ``## Judgment Compliance`` section,
  or declares a deviation without a well-formed citation, is REJECTED (打回).
* **Semantic gate** (the main agent's REVIEW): the format gate cannot catch a
  subagent that LIES (claims compliance while violating); the main agent
  reviews the report against the bound capsules and may reject via
  ``review_subagent``. The two gates each do their own job.

Capsules come from the library through the FULL consumption contract
(plan-load → load, mirroring ``KdnaActivationStore.activate``): a licensed or
password-protected asset that cannot load now FAILS CLOSED and refuses the
spawn — compliance injection never bypasses authorization. Digests ride the
audit so deviations can be matched to exact bytes (审计要能对到具体字节).
"""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

from ..kdna_injection import (
    _compact_shrink,
    _COMPACT_TARGET_CHARS,
    _dig_compact,
    _render_capsule,
    rendering_for_model,
)
from ..tools import kdna_core as _core

# Hard cap per injected asset block — the same capacity discipline as the
# workspace-active injection (Wave 10 §5.3).
_MAX_CHARS = 6_000

COMPLIANCE_HEADING = "## Judgment Compliance"

_CONTRACT_LINE = (
    "你的决策必须遵从该判断；偏离任何公理/边界时，必须在报告的 "
    f"{COMPLIANCE_HEADING} 节引用条目说明理由。"
    "(Your decisions must comply with this judgment; if you deviate from any "
    "axiom or boundary, you must cite the entry in the report's "
    f"{COMPLIANCE_HEADING} section and explain why.)"
)

# The exact report section the subagent must produce — kept machine-parseable.
REPORT_CONTRACT_TEMPLATE = (
    "Report contract: your final message MUST contain a section:\n"
    f"{COMPLIANCE_HEADING}\n"
    "with one line per bound judgment asset, in this exact shape:\n"
    "- <asset_id>: compliant\n"
    "- <asset_id>: deviated [deviation: <asset_id> <axiom-or-boundary entry>] <reason>\n"
    "A deviation without a citation is rejected (打回)."
)

_DEVIATION_TAG = re.compile(
    r"\[deviation:\s*(?P<asset>[^\s\]]+)\s+(?P<ref>[^\]]+)\]"
)
_DECLARATION = re.compile(
    r"^\s*[-*]\s*(?P<asset>\S+)\s*:\s*(?P<status>compliant|deviated)\b(?P<rest>.*)$",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- #
# resolution — full load contract, fail-closed
# --------------------------------------------------------------------------- #

def resolve_compliance_assets(
    workspace: str,
    refs: list[dict[str, Any]],
    library: Any,
    format_adapters: Optional[dict[str, Callable[[str, str], Optional[dict[str, Any]]]]] = None,
) -> dict[str, Any]:
    """Resolve judgment-compliance refs to loaded capsules via the official
    consumption contract. Returns ``{ok, assets}`` or ``{ok: False, error}``.

    Fail-closed gates (any one trips → the whole spawn is refused):
    * asset not in the library, or disabled;
    * plan-load does not yield can-load-now (``needs_password`` /
      ``needs_account``) — spawn carries no credential surface and never
      bypasses authorization;
    * load failure.

    ``format_adapters`` is an optional caller-supplied map of
    ``asset_id -> adapter(asset_id, path) -> capsule | None``. It is the ONLY
    permitted escape hatch for known format-incompatible assets, and the caller
    (satellite orchestration) is responsible for binding it to a single pinned
    asset, exact SHA-256, exact Git pin, and a controlled path. Without an
    adapter, or if the adapter returns ``None``, the gate stays fail-closed.
    """
    resolved: list[dict[str, Any]] = []
    for ref in refs or []:
        asset_id = (ref.get("asset_id") or "").strip()
        entry = None
        for e in library.assets():
            if e.get("asset_id") == asset_id:
                entry = e
                break
        if entry is None:
            return {"ok": False,
                    "error": f"judgment asset not in library (fail-closed): {asset_id}"}
        if entry.get("state") == "disabled":
            return {"ok": False,
                    "error": f"judgment asset is disabled in the library (fail-closed): {asset_id}"}

        path = str(library.root / entry["file"])
        plan = _core.plan_load(path, workspace=workspace)
        plan_payload = plan.get("plan") or plan.get("json") or {}

        if plan.get("ok") and _can_load(plan_payload):
            loaded = _core.load(path, profile="compact", workspace=workspace)
            if not loaded.get("ok"):
                return {"ok": False,
                        "error": f"load failed for {asset_id}", "detail": loaded}
            capsule = loaded.get("capsule") or loaded.get("json") or {}
        else:
            # Optional caller-bound format adapter (satellite-only, pinned).
            adapter = (format_adapters or {}).get(asset_id)
            capsule = adapter(asset_id, path) if adapter else None
            if capsule is None:
                state = plan_payload.get("state") or "not-loadable"
                return {
                    "ok": False,
                    "error": (
                        f"judgment asset {asset_id} is not loadable right now "
                        f"(plan state: {state}) — spawn refused, authorization is "
                        "never bypassed"
                    ),
                    "plan": plan_payload,
                }

        resolved.append({
            "asset_id": asset_id,
            "version": entry.get("version"),
            # Library index digest — the exact bytes this capsule came from.
            "digest": entry.get("sha256"),
            "governs": ref.get("governs", ""),
            "capsule": capsule,
        })
    return {"ok": True, "assets": resolved}


def _can_load(plan_payload: Any) -> bool:
    """Boolean loadability from a heterogeneous LoadPlan (mirror of the
    activation store's ``_read_can_load``): only an affirmative signal passes."""
    if not isinstance(plan_payload, dict):
        return False
    for key in ("can_load_now", "canLoadNow", "loadable", "ready"):
        if key in plan_payload:
            return bool(plan_payload[key])
    state = plan_payload.get("state")
    if isinstance(state, str):
        return state.lower() in ("ready", "loadable", "ok")
    return False


# --------------------------------------------------------------------------- #
# injection rendering
# --------------------------------------------------------------------------- #

def render_compliance_blocks(
    resolved: list[dict[str, Any]], model: str
) -> str:
    """Render one injection block per resolved asset + the report contract.

    Capsule rendering reuses the sanctioned consumption renderer
    (``_dig_compact`` + ``_render_capsule``); the tier selection follows
    ``rendering_for_model`` exactly like the workspace-active injection.
    """
    if not resolved:
        return ""
    compact_tier = rendering_for_model(model) == "compact"
    parts: list[str] = []
    for asset in resolved:
        parts.append(_render_one(asset, compact_tier=compact_tier))
    parts.append(REPORT_CONTRACT_TEMPLATE)
    return "\n\n".join(parts)


def _render_one(asset: dict[str, Any], *, compact_tier: bool) -> str:
    capsule = asset.get("capsule") or {}
    compact = _dig_compact(capsule)
    body = _render_capsule(compact)
    if compact_tier and len(body) > _COMPACT_TARGET_CHARS:
        body = _compact_shrink(compact, body)

    governs = asset.get("governs") or ""
    lines = [
        "## Task-level judgment compliance (判断遵从)",
        (
            f"Judgment asset **{asset['asset_id']}**"
            + (f" v{asset['version']}" if asset.get("version") else "")
            + " governs this task"
            + (f": {governs}" if governs else ".")
        ),
    ]
    if asset.get("digest"):
        lines.append(f"Provenance digest: `{asset['digest']}`")
    lines.append(_CONTRACT_LINE)
    lines.append("")
    lines.append(body)
    block = "\n".join(lines)
    if len(block) > _MAX_CHARS:
        block = block[:_MAX_CHARS] + "\n… (capsule truncated)"
    return block


# --------------------------------------------------------------------------- #
# format gate — deterministic deviation check
# --------------------------------------------------------------------------- #

def check_compliance(
    report: str, bound_assets: list[dict[str, Any]]
) -> dict[str, Any]:
    """The deterministic format gate over the subagent's final report.

    Rules:
    * nothing bound → accepted (no gate to apply);
    * bound but no ``## Judgment Compliance`` section → REJECTED;
    * a bound asset with no declaration line → REJECTED;
    * ``deviated`` without a well-formed ``[deviation: <bound-asset> <ref>]``
      citation → REJECTED;
    * otherwise ACCEPTED, with every cited deviation recorded alongside the
      asset DIGEST so the audit matches exact bytes.

    This gate checks the FORM of compliance. A report that lies (claims
    ``compliant`` while the output violates) passes here by design — catching
    that is the main agent's semantic REVIEW gate.
    """
    if not bound_assets:
        return {"accepted": True, "deviations": [], "reasons": []}

    section = _extract_section(report or "")
    if section is None:
        return {
            "accepted": False,
            "deviations": [],
            "reasons": [f"missing required section: {COMPLIANCE_HEADING}"],
        }

    bound_ids = {a["asset_id"]: a for a in bound_assets}
    declarations: dict[str, dict[str, Any]] = {}
    for line in section.splitlines():
        m = _DECLARATION.match(line)
        if m and m.group("asset") in bound_ids:
            declarations[m.group("asset")] = {
                "status": m.group("status").lower(),
                "rest": m.group("rest") or "",
            }

    reasons: list[str] = []
    deviations: list[dict[str, Any]] = []
    for asset_id, asset in bound_ids.items():
        decl = declarations.get(asset_id)
        if decl is None:
            reasons.append(f"no compliance declaration for bound asset: {asset_id}")
            continue
        if decl["status"] == "compliant":
            continue
        tag = _DEVIATION_TAG.search(decl["rest"])
        if tag is None:
            reasons.append(
                f"deviation declared for {asset_id} without a citation — "
                "expected [deviation: <asset_id> <entry>]"
            )
            continue
        if tag.group("asset") not in bound_ids:
            reasons.append(
                f"deviation citation references an unbound asset: {tag.group('asset')}"
            )
            continue
        deviations.append({
            "asset_id": asset_id,
            "digest": asset.get("digest"),
            "entry": tag.group("ref").strip(),
            "reason": _DEVIATION_TAG.sub("", decl["rest"]).strip(" -:："),
        })

    return {"accepted": not reasons, "deviations": deviations, "reasons": reasons}


def _extract_section(report: str) -> str | None:
    """The ``## Judgment Compliance`` section body, or None when absent."""
    lines = report.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip().lower() == COMPLIANCE_HEADING.lower():
            start = i + 1
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start, len(lines)):
        if lines[j].startswith("## "):
            end = j
            break
    return "\n".join(lines[start:end])
