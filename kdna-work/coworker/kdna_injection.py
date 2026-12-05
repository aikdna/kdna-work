"""KDNA active-asset injection into agent instructions (Phase 7).

When a KDNA judgment asset is *active* in the current workspace (see
``coworker/tools/kdna_activation.py``), its compact Runtime Capsule is the
sanctioned consumption artifact.  This module projects the capsule into a
system-prompt block so the agent reasons *with* the loaded judgment —
axioms, boundaries, value order — without the user re-pasting anything.

Design constraints
------------------
* **Additive only** — one call site in ``coworker/agent.py``; the upstream
  prompt-assembly logic is untouched (sync-friendly).
* **Read-only** — never writes; a missing/corrupt ledger simply yields ``""``.
* **Bounded** — the block is capped at ``_MAX_CHARS`` so a huge capsule cannot
  blow the context window.
* **Transparent** — the block tells the model exactly where the judgment came
  from (asset id, version, digest) so provenance is never ambiguous.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Optional

_STATE_FILE = "kdna-activation.json"
_MAX_CHARS = 6_000  # hard cap on the injected full block
# Compact rendering budget: the FULL semantic payload (all boundaries/misuse,
# concise axioms/judgments, patterns/范例) must fit without truncating a boundary
# or misuse warning mid-phrase. ~1500 chars triggers shrinking; _COMPACT_MAX_CHARS
# enforces a strict ceiling well below _MAX_CHARS so compact is always shorter
# than full on large assets.
_COMPACT_TARGET_CHARS = 1_500
_COMPACT_MAX_CHARS = 2_000

_FULL_TAIL_ANCHOR = (
    "These axioms and boundaries are standing judgment guidance. Apply them "
    "to this task; do not treat them as optional suggestions."
)
_COMPACT_TAIL_ANCHOR = (
    "Output contract: first give your judgment, then cite the axiom or "
    "范文 that governs it. If none applies, say so explicitly."
)
_FULL_TRUNCATION_MARKER = "\n… (capsule truncated)"
_COMPACT_TRUNCATION_MARKER = "\n… (additional items omitted for compact budget)"


def _load_ledger(workspace: str | Path) -> Optional[dict[str, Any]]:
    """Read the workspace's activation ledger as-is, or ``None``. Never raises —
    injection must never break the agent."""
    try:
        ledger_path = Path(workspace) / ".coworker" / _STATE_FILE
        if not ledger_path.is_file():
            return None
        return json.loads(ledger_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _load_active_record(workspace: str | Path) -> Optional[dict[str, Any]]:
    """The ACTIVE record of the workspace's activation ledger, or ``None``."""
    data = _load_ledger(workspace)
    return _find_active(data) if data else None


#: 第 155 件 · **数据位 3**（条目级只读投影）：这些段就是 capsule 里"判断条目"的所在。
#: 兼容 0.1/0.5 (``axioms``/``boundaries``/``patterns``/``value_order``) 与 0.6 (``judgments``/``misuse``)。
_ITEM_SECTIONS = ("axioms", "judgments", "boundaries", "misuse", "patterns", "value_order")


def _item_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _judgment_text(item: Any) -> str:
    """Stable text projection of one 0.6 judgment entry (used for hashing and rendering)."""
    if isinstance(item, str):
        return item.strip()
    if not isinstance(item, dict):
        return str(item).strip()
    core_expr = item.get("core_expression") if isinstance(item.get("core_expression"), dict) else {}
    stmt = str(item.get("statement") or core_expr.get("statement") or "").strip()
    focus = str(item.get("focus") or "").strip()
    if stmt and focus and stmt != focus:
        return f"{focus} — {stmt}"
    if stmt:
        return stmt
    if focus:
        return focus
    return _stringify(item).strip()


def adopted_items(record: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """**只读投影**：这一份激活资产的 capsule 里被渲染出来的判断条目，逐条给稳定坐标。

    形状：``[{"section": "axioms", "index": 1, "digest": "<sha256 前 12 位>"}, …]``
    （0.6 ``judgments[]`` 条目带稳定 ``judgment_id`` 坐标字段）。
    **不复制正文**（正文已经在注入的 capsule 块里），**只给"这一轮采用了哪几条"的坐标**，
    所以它既小又稳定；**来源就是注入时已经选中的那几条**（同一份 `capsule_summary`）。
    ``digest`` 让"同一条目"在两侧可核对（不依赖对方格式）。
    """
    if not isinstance(record, dict):
        return []
    compact = _dig_compact(record.get("capsule_summary") or {})
    if not compact:
        return []
    out: list[dict[str, Any]] = []
    hq = compact.get("highest_question") or compact.get("highestQuestion")
    if hq:
        out.append({"section": "highest_question", "index": 1, "digest": _item_digest(str(hq))})
    for section in _ITEM_SECTIONS:
        value = compact.get(section)
        if isinstance(value, list):
            for index, item in enumerate(value, 1):
                text = _judgment_text(item) if section == "judgments" else _stringify(item)
                if text:
                    coord: dict[str, Any] = {
                        "section": section,
                        "index": index,
                        "digest": _item_digest(text),
                    }
                    if section == "judgments" and isinstance(item, dict):
                        jid = item.get("id") or item.get("judgment_id")
                        if isinstance(jid, str) and jid:
                            coord["judgment_id"] = jid
                    out.append(coord)
        elif isinstance(value, str) and value:
            out.append({"section": section, "index": 1, "digest": _item_digest(value)})
    return out


def active_asset_meta(workspace: str | Path) -> Optional[dict[str, Any]]:
    """Identity of the workspace's active judgment asset — the SAME record whose
    capsule is injected into engine instructions at build time.

    Returns ``{asset_id, title, version}`` (title best-effort) or ``None``，**并加两个只读投影**：

    * **数据位 1（第 155 件）· ``path``**：这份资产在**本机的路径** ——
      **不新增状态**，直接投影激活账里的 ``active``（`KdnaActivationStore.activate()` 写的就是
      resolve 过的绝对路径）。运维/面板由此能回答"这一轮用的是哪个文件"。
    * **数据位 3（第 155 件）· ``adopted``**：条目级坐标清单（见 :func:`adopted_items`）。

    两个字段都是**只读投影**：拿不到就不放（键直接不出现），调用方无需为空值分支。
    This is the per-turn attribution source: it reflects exactly what the engine
    carries, not the current activation ledger (a mid-session activation does not
    rebuild the cached engine's instructions).
    """
    ledger = _load_ledger(workspace)
    if not ledger:
        return None
    record = _find_active(ledger)
    if record is None:
        return None
    return _asset_meta(ledger, record)


def _asset_meta(ledger: dict[str, Any], record: dict[str, Any]) -> Optional[dict[str, Any]]:
    identity = record.get("identity") or {}
    asset_id = identity.get("asset_id") or record.get("asset_id") or None
    version = identity.get("version") or record.get("version") or None
    title = identity.get("title") or record.get("title") or record.get("name") or None
    if asset_id is None and title is None:
        return None
    meta: dict[str, Any] = {"asset_id": asset_id, "title": title, "version": version}
    capsule = record.get("capsule_summary")
    if record.get("engine") == "kdna-native" and isinstance(capsule, dict):
        if isinstance(file_sha256 := capsule.get("file_sha256"), str):
            meta["file_sha256"] = file_sha256
    active_path = ledger.get("active")
    if isinstance(active_path, str) and active_path:
        meta["path"] = active_path
    adopted = adopted_items(record)
    if adopted:
        meta["adopted"] = adopted
    return meta


def active_capsule_context(
    workspace: str | Path, *, compact: bool = False,
) -> tuple[str, Optional[dict[str, Any]]]:
    """Freeze the rendered capsule and its source from the same activation record."""
    ledger = _load_ledger(workspace)
    record = _find_active(ledger) if ledger else None
    if record is None:
        return "", None
    block = render_compact_block(record) if compact else _format_block(record)
    meta = _asset_meta(ledger, record)
    if meta and meta.get("file_sha256") and meta.get("adopted"):
        meta["adopted"] = [item for item in meta["adopted"]
                           if not item.get("judgment_id") or f"[{item['judgment_id']}]" in block]
    return block, meta


def active_capsule_block(
    workspace: str | Path,
    *,
    compact: bool = False,
    two_step: bool = True,
) -> str:
    """Return a system-prompt block for the workspace's active KDNA asset.

    Returns ``""`` when nothing is active or the ledger is unreadable —
    callers can append unconditionally.

    ``compact=True`` uses the small-model rendering mode (~1500 chars, patterns
    included, optional two-step output contract) — the J-Bench injection fix.
    """
    record = _load_active_record(workspace)
    if record is None:
        return ""
    if compact:
        return render_compact_block(record, two_step=two_step)
    return _format_block(record)


# --------------------------------------------------------------------------- #
# internals
# --------------------------------------------------------------------------- #

def _find_active(data: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Locate the single active record in the activation ledger.

    Ledger layout (KdnaActivationStore)::

        {"assets": {"<abs_path>": record, ...}, "active": "<abs_path>"}
    """
    active_path = data.get("active")
    assets = data.get("assets")
    if isinstance(assets, dict):
        if active_path and isinstance(assets.get(active_path), dict):
            rec = assets[active_path]
            if rec.get("state") == "active":
                return rec
        # fallback: scan for any active record
        for rec in assets.values():
            if isinstance(rec, dict) and rec.get("state") == "active":
                return rec
    # flat single-record layout (defensive)
    if data.get("state") == "active":
        return data
    return None


def _trim_body(body: str, max_chars: int, marker: str) -> str:
    """Trim ``body`` to at most ``max_chars`` characters cleanly on line boundaries.

    Never leaves a dangling section heading (``**Section:**``) right before ``marker``.
    Falls back to a clean character slice when even the first content line alone exceeds
    the available text budget.
    """
    if not body or max_chars <= 0:
        return ""
    if len(body) <= max_chars:
        return body
    text_budget = max_chars - len(marker)
    if text_budget <= 0:
        return ""
    lines = body.splitlines()
    kept: list[str] = []
    used = 0
    for line in lines:
        extra = len(line) + (1 if kept else 0)
        if used + extra > text_budget:
            break
        kept.append(line)
        used += extra
    while kept and kept[-1].startswith("**") and kept[-1].endswith(":**"):
        kept.pop()
    if kept:
        prefix = "\n".join(kept).rstrip()
        if prefix:
            return prefix + marker
    sliced = body[:text_budget].rstrip()
    if not sliced:
        return ""
    return sliced + marker


def _assemble_bounded_block(
    *,
    header: str,
    warnings: str,
    body: str,
    footer: str,
    max_chars: int,
    truncation_marker: str,
) -> str:
    """Assemble ``header + warnings + body + footer`` reserving exact budget for
    ``header``, ``warnings`` (``boundaries`` + ``misuse``), and ``footer`` BEFORE
    trimming ``body``.

    ``boundaries``, ``misuse``, and ``footer`` (tail anchor) are NEVER truncated even
    when ``body`` (axioms / judgments) is arbitrarily large.
    """
    reserved_parts = [part for part in (header, warnings, footer) if part]
    base_without_body = "\n\n".join(reserved_parts)
    if not body:
        return base_without_body
    # Adding a non-empty body between (header/warnings) and footer introduces one
    # additional "\n\n" separator (2 chars).
    if len(base_without_body) + 2 + len(body) <= max_chars:
        return "\n\n".join(part for part in (header, warnings, body, footer) if part)
    remaining = max_chars - len(base_without_body) - 2
    trimmed_body = _trim_body(body, remaining, truncation_marker) if remaining > 0 else ""
    return "\n\n".join(part for part in (header, warnings, trimmed_body, footer) if part)


def _format_block(record: dict[str, Any]) -> str:
    """Project the activation record into a bounded prompt block.

    ``boundaries`` and ``misuse`` warnings are placed first (right after the header)
    and their budget — along with the header and tail anchor — is reserved in full
    before any truncation is applied to the remaining body.
    """
    identity = record.get("identity") or {}
    asset_id = identity.get("asset_id") or record.get("asset_id") or "unknown"
    version = identity.get("version") or record.get("version") or ""
    digest = identity.get("digest") or record.get("digest") or ""
    title = identity.get("title") or record.get("title") or ""

    capsule = record.get("capsule_summary") or {}
    compact = _dig_compact(capsule)

    lines: list[str] = []
    lines.append("## Active KDNA judgment asset")
    header = f"A judgment asset is ACTIVE in this workspace: **{asset_id}**"
    if version:
        header += f" v{version}"
    if title:
        header += f" — {title}"
    lines.append(header + ".")
    lines.append(
        "Its Runtime Capsule (compact profile, loaded via the official "
        "inspect → validate → plan-load → load contract) follows. "
        "Treat these axioms and boundaries as standing judgment guidance "
        "for this workspace; cite the relevant axiom when it influences a decision."
    )
    if digest:
        lines.append(f"Provenance digest: `{digest}`")
    header_text = "\n".join(lines)

    warnings = _render_warnings(compact)
    body = _render_body(compact, concise=False)
    if not warnings and not body:
        # Fallback: dump a bounded JSON view so something useful is injected.
        body = json.dumps(capsule, ensure_ascii=False, indent=1, default=str)

    return _assemble_bounded_block(
        header=header_text,
        warnings=warnings,
        body=body,
        footer=_FULL_TAIL_ANCHOR,
        max_chars=_MAX_CHARS,
        truncation_marker=_FULL_TRUNCATION_MARKER,
    )


def _dig_compact(capsule: Any) -> dict[str, Any]:
    """Best-effort locate the semantic content inside a capsule summary.

    The compact Runtime Capsule puts judgment content under ``context``
    (highest_question, axioms, boundaries, value_order, judgment_role).
    """
    if not isinstance(capsule, dict):
        return {}
    # Primary: the "context" key holds the semantic judgment fields.
    ctx = capsule.get("context")
    if isinstance(ctx, dict):
        return ctx
    for key in ("compact", "profiles", "capsule", "content"):
        val = capsule.get(key)
        if isinstance(val, dict):
            if key == "profiles":
                comp = val.get("compact")
                if isinstance(comp, dict):
                    return comp
                return val
            return val
    return capsule


def _stringify(item: Any) -> str:
    """Flatten a boundary/value/judgment entry (str or dict) into readable text."""
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        core_expr = item.get("core_expression")
        if isinstance(core_expr, dict) and core_expr.get("statement"):
            return str(core_expr["statement"])
        # Simple single-statement shapes.
        for key in ("statement", "rule", "text", "description", "boundary", "focus"):
            if item.get(key):
                return str(item[key])
        # Rich KDNA boundary shape: scope / out_of_scope / acceptable_exceptions.
        if "scope" in item or "out_of_scope" in item:
            bits: list[str] = []
            if item.get("scope"):
                bits.append(f"In scope: {item['scope']}")
            if item.get("out_of_scope"):
                bits.append(f"Out of scope: {item['out_of_scope']}")
            exceptions = item.get("acceptable_exceptions")
            if isinstance(exceptions, list) and exceptions:
                bits.append("Acceptable exceptions: " + "; ".join(str(e) for e in exceptions))
            if bits:
                return " — ".join(bits)
        parts = [f"{k}: {v}" for k, v in item.items() if v]
        return "; ".join(parts) if parts else json.dumps(item, ensure_ascii=False)
    return str(item)


def _render_warnings(compact: dict[str, Any]) -> str:
    """Render high-priority safety guardrails (``boundaries`` + ``misuse``) first."""
    if not compact:
        return ""
    out: list[str] = []

    boundaries = compact.get("boundaries")
    if isinstance(boundaries, list) and boundaries:
        out.append("**Boundaries (do not cross):**")
        for b in boundaries:
            out.append(f"- {_stringify(b)}")

    misuse = compact.get("misuse")
    if isinstance(misuse, list) and misuse:
        out.append("**Misuse warnings (avoid):**")
        for m in misuse:
            out.append(f"- {_stringify(m)}")

    return "\n".join(out)


def _render_body(compact: dict[str, Any], *, concise: bool = False) -> str:
    """Render the trimmable capsule body (everything except boundaries/misuse).

    When ``concise=True``, drops verbose ``full_statement`` (keeping ``one_sentence``),
    ``applies_when``, judgment ``Focus:``/``Scope:`` sub-lines, and secondary metadata
    (``value_order`` / ``judgment_role`` / ``summary``).
    """
    if not compact:
        return ""
    out: list[str] = []

    hq = compact.get("highest_question") or compact.get("highestQuestion")
    if hq:
        out.append(f"**Highest question:** {hq}")

    axioms = compact.get("axioms")
    if isinstance(axioms, list) and axioms:
        out.append("**Axioms:**")
        for i, ax in enumerate(axioms, 1):
            if isinstance(ax, dict):
                one = ax.get("one_sentence") or ax.get("oneSentence") or ""
                full = ax.get("full_statement") or ax.get("fullStatement") or ""
                text = one or full or json.dumps(ax, ensure_ascii=False)
                out.append(f"{i}. {text}")
                if not concise:
                    if full and one and full != one:
                        out.append(f"   {full}")
                    applies = ax.get("applies_when") or ax.get("appliesWhen")
                    if isinstance(applies, list) and applies:
                        out.append(f"   Applies when: {'; '.join(str(a) for a in applies)}")
            else:
                out.append(f"{i}. {ax}")

    judgments = compact.get("judgments")
    if isinstance(judgments, list) and judgments:
        out.append("**Judgments:**")
        for i, item in enumerate(judgments, 1):
            if isinstance(item, dict):
                jid = str(item.get("id") or item.get("judgment_id") or "").strip()
                core_expr = (
                    item.get("core_expression")
                    if isinstance(item.get("core_expression"), dict)
                    else {}
                )
                stmt = str(item.get("statement") or core_expr.get("statement") or "").strip()
                focus = str(item.get("focus") or "").strip()
                scope = str(item.get("scope") or "").strip()
                prefix = f"[{jid}] " if jid else ""
                body_text = stmt or focus or json.dumps(item, ensure_ascii=False)
                out.append(f"{i}. {prefix}{body_text}")
                if not concise:
                    if focus and stmt and focus != stmt:
                        out.append(f"   Focus: {focus}")
                    if scope:
                        out.append(f"   Scope: {scope}")
            else:
                out.append(f"{i}. {item}")

    if not concise:
        value_order = compact.get("value_order") or compact.get("valueOrder")
        if isinstance(value_order, list) and value_order:
            out.append(
                "**Value order (highest first):** "
                + " > ".join(_stringify(v) for v in value_order)
            )

        role = compact.get("judgment_role") or compact.get("judgmentRole")
        if isinstance(role, dict):
            acts = role.get("acts_as") or role.get("actsAs")
            not_acts = role.get("does_not_act_as") or role.get("doesNotActAs")
            if acts:
                out.append(f"**Acts as:** {acts}")
            if not_acts:
                out.append(f"**Does not act as:** {not_acts}")

    patterns = compact.get("patterns")
    if isinstance(patterns, list) and patterns:
        if concise:
            out.append("**范文:**")
            for p in patterns:
                if isinstance(p, dict):
                    text = p.get("text") or p.get("statement") or p.get("example") or ""
                    if text:
                        out.append(f"- {text}")
                elif isinstance(p, str):
                    out.append(f"- {p}")
        else:
            out.append("**范文（patterns）——范例比抽象规则更重要，引用时对照:**")
            for p in patterns:
                if isinstance(p, dict):
                    name = p.get("name") or ""
                    text = p.get("text") or p.get("statement") or p.get("example") or ""
                    note = p.get("note") or ""
                    label = f" [{name}]" if name else ""
                    out.append(f"- {text}{label}")
                    if note:
                        out.append(f"  ({note})")
                elif isinstance(p, str):
                    out.append(f"- {p}")

    if not concise:
        summary = compact.get("summary")
        if summary:
            out.append(f"**Summary:** {summary}")

    return "\n".join(out)


def _render_capsule(compact: dict[str, Any]) -> str:
    """Render the semantic fields of a compact capsule as readable markdown.

    Places ``boundaries`` and ``misuse`` warnings first so safety constraints are
    never buried behind verbose axioms/judgments. INCLUDES ``patterns`` (范文/范例).
    """
    if not compact:
        return ""
    warnings = _render_warnings(compact)
    body = _render_body(compact, concise=False)
    return "\n\n".join(part for part in (warnings, body) if part)


def render_compact_block(record: dict[str, Any], *, two_step: bool = True) -> str:
    """Compact rendering mode for small-model injection (B1).

    Differences from the full ``_format_block``:
    * places ``boundaries`` and ``misuse`` warnings first and reserves 100% of
      header + warnings + footer budget before trimming the body;
    * enforces ``_COMPACT_MAX_CHARS`` (strictly below ``_MAX_CHARS``) so compact
      is always shorter than full on large assets while keeping every boundary
      and misuse warning whole (never cut mid-phrase);
    * includes patterns (范文) — taste judgments need examples;
    * optional two-step output contract: judge first, then cite the axiom.
    """
    identity = record.get("identity") or {}
    asset_id = identity.get("asset_id") or record.get("asset_id") or "unknown"
    capsule = record.get("capsule_summary") or {}
    compact = _dig_compact(capsule)

    header = "\n".join(
        [
            "## Active KDNA judgment asset",
            (
                f"A judgment asset is ACTIVE: **{asset_id}**. Follow these axioms, "
                "boundaries, and 范文 as standing judgment guidance."
            ),
        ]
    )
    footer = _COMPACT_TAIL_ANCHOR if two_step else ""

    reserved_outer = len(header) + (len(footer) + 2 if footer else 0) + 2
    capsule_budget = max(0, _COMPACT_MAX_CHARS - reserved_outer)

    full_capsule = _render_capsule(compact)
    if len(full_capsule) > _COMPACT_TARGET_CHARS or len(full_capsule) > capsule_budget:
        capsule_text = _compact_shrink(compact, full_capsule, max_chars=capsule_budget)
    else:
        capsule_text = full_capsule

    return "\n\n".join(part for part in (header, capsule_text, footer) if part)


# --------------------------------------------------------------------------- #
# rendering selection by model tier (B1c measurement → runtime policy)
# --------------------------------------------------------------------------- #

def rendering_for_model(model: str) -> str:
    """Which capsule rendering a model gets: ``compact`` for the measured
    small/local judgment tier, ``full`` for everything else.

    B1 evidence: on the discriminative suite compact and full injection quality
    were indistinguishable for the 2-4B local models, while compact costs
    ~540 chars instead of ~6000 — so the small tier defaults to compact. Cloud
    models keep ``full``: they have the context budget and the measurement does
    not cover them (never extrapolate a verdict beyond its measured tier).
    """
    from .tools.ollama_setup import is_small_tier

    return "compact" if is_small_tier(model or "") else "full"


def injection_policy() -> dict[str, Any]:
    """The machine-readable selection logic — surfaced verbatim on the settings
    page so the user can see exactly which tier gets which rendering."""
    from .tools.ollama_setup import RECOMMENDED_MODELS

    return {
        "policy": "by-model-tier",
        "small_tier": {
            "rendering": "compact",
            "models": [m["name"] for m in RECOMMENDED_MODELS],
        },
        "cloud_tier": {"rendering": "full"},
    }


def _compact_shrink(
    compact: dict[str, Any],
    body: str,
    *,
    max_chars: Optional[int] = None,
) -> str:
    """Rebuild the render at compact size under an explicit character ceiling.

    Always places ``boundaries`` and ``misuse`` warnings first and keeps them
    100% intact; drops verbose axiom ``full_statements``, ``applies_when``, and
    long metadata, then trims the remaining concise body cleanly to fit within
    the leftover budget.
    """
    warnings = _render_warnings(compact)
    concise_body = _render_body(compact, concise=True)
    cap = (_COMPACT_MAX_CHARS - 350) if max_chars is None else max_chars
    if not concise_body:
        return warnings
    if warnings:
        remaining = cap - len(warnings) - 2
    else:
        remaining = cap
    if remaining <= 0:
        return warnings
    if len(concise_body) > remaining:
        concise_body = _trim_body(concise_body, remaining, _COMPACT_TRUNCATION_MARKER)
    return "\n\n".join(part for part in (warnings, concise_body) if part)
