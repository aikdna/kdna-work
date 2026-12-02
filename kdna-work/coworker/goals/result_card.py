"""W-7 T2 — delivery result card (交付结果卡片).

The satellite receipt is a PROMPT-LEVEL soft contract (``PRODUCTION_PERSONA``
is an English instruction, not a schema): its inner JSON is not guaranteed to
carry the artifact path, the gate report path, or ``subject.kind``. Those live
in the perception-report@0.1.0 envelope (``subject.kind`` + ``subject.ref`` +
``status``/``reason``), which is a SEPARATE artifact and is not materialized on
the goal today.

This module therefore does NOT assume the receipt shape. ``emit_result_card``
merges three sources, in trust order:

  1. explicit args the AGENT supplies (it just read the receipt + perception
     report, so it knows the paths — the honest source of truth);
  2. a defensive parse of ``decision_audit.receipts`` (best effort: the receipt
     file path is always present via ``read_receipt``; artifact/gate/subject
     keys are extracted only when the raw receipt JSON happens to carry them);
  3. degradation — when the minimum field set (artifact path + receipt path +
     gate result + one-line summary) cannot be satisfied, the card degrades to
     a "receipt link + text" form. It NEVER renders a field-less full card and
     NEVER raises.

Pure, dependency-free, and unit-testable.
"""

from __future__ import annotations

from typing import Any, Optional

# subject.kind → preview affordance. "video" → HTML5 playback, "slide" → page
# turn, "image" → lightbox. Unknown kinds degrade to a plain artifact link (the
# preview zone is satellite-neutral and refuses to guess).
SUBJECT_KINDS = ("video", "slide", "image")

# The minimum field set (Owner #6-2, 硬性). Missing any one → degraded card.
_MIN_FIELDS = ("artifact_path", "receipt_path", "gate_result", "summary")


def _first_str(*values: Any) -> Optional[str]:
    for v in values:
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def parse_receipt(receipt_norm: Any) -> dict[str, Any]:
    """Defensive extraction from ONE normalized satellite receipt.

    ``receipt_norm`` is the shape ``read_receipt`` (satellites/production.py)
    returns: ``{kind, path, exists, receipt: <raw JSON>, at}``. We accept any
    dict and pull out what we can — the receipt path is the only stable field;
    everything else is best-effort over the raw JSON, which may carry
    ``artifact_path`` / ``artifact`` / ``ref`` / ``subject.ref`` (perception
    envelope) / ``gate`` / ``report`` / ``passed`` / ``status`` / ``format``.
    """
    out: dict[str, Any] = {}
    if not isinstance(receipt_norm, dict):
        return out
    out["receipt_path"] = _first_str(receipt_norm.get("path"))
    raw = receipt_norm.get("receipt")
    if not isinstance(raw, dict):
        return out

    subject = raw.get("subject")
    if isinstance(subject, dict):
        out["subject_kind"] = _first_str(subject.get("kind"))
        out["artifact_path"] = _first_str(
            subject.get("ref"), subject.get("artifact"), subject.get("path")
        )
    out["artifact_path"] = _first_str(
        out.get("artifact_path"),
        raw.get("artifact_path"),
        raw.get("artifact"),
        raw.get("ref"),
        raw.get("output"),
        raw.get("output_path"),
    )
    out["report_path"] = _first_str(
        raw.get("report_path"), raw.get("gate_report"), raw.get("report")
    )
    # A nested gate/report object may itself carry a path/status.
    for key in ("gate", "report"):
        nested = raw.get(key)
        if isinstance(nested, dict):
            out["artifact_path"] = _first_str(
                out.get("artifact_path"),
                nested.get("artifact_path"),
                nested.get("artifact"),
                nested.get("path"),
            )
            out["report_path"] = _first_str(
                out.get("report_path"),
                nested.get("report_path"),
                nested.get("path") if key == "report" else None,
            )
            if out.get("gate_result") is None:
                out["gate_result"] = _first_str(
                    nested.get("status"), nested.get("verdict"), nested.get("result")
                )
    # Flat gate-result fields.
    if out.get("gate_result") is None:
        out["gate_result"] = _first_str(
            raw.get("status"), raw.get("verdict"), raw.get("result")
        )
    # `passed: bool` (the render-manifest shape) folds into gate_result.
    if out.get("gate_result") is None and isinstance(raw.get("passed"), bool):
        out["gate_result"] = "passed" if raw["passed"] else "failed"
    return {k: v for k, v in out.items() if v}


def build_result_card(
    goal: Optional[dict[str, Any]],
    summary: str,
    explicit: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Compose the ``role:"result"`` message payload.

    Returns a dict ALWAYS carrying ``degraded`` (bool) plus the best-effort
    fields. When ``degraded`` is False the minimum field set is guaranteed;
    when True the card is the "receipt link + text" form and never claims the
    full field set.
    """
    explicit = explicit or {}
    summary = (summary or "").strip()

    merged: dict[str, Any] = {
        "subject_kind": _first_str(explicit.get("subject_kind")),
        "artifact_path": _first_str(explicit.get("artifact_path")),
        "receipt_path": _first_str(explicit.get("receipt_path")),
        "report_path": _first_str(explicit.get("report_path")),
        "gate_result": _first_str(explicit.get("gate_result")),
    }

    # Merge defensive receipt parse under explicit args (explicit wins).
    receipts: list[dict[str, Any]] = []
    raw_receipt: Any = None
    if isinstance(goal, dict):
        audit = goal.get("decision_audit")
        if isinstance(audit, dict):
            raw_receipts = audit.get("receipts")
            if isinstance(raw_receipts, list):
                for entry in raw_receipts:
                    if not isinstance(entry, dict):
                        continue
                    parsed = parse_receipt(entry.get("receipt"))
                    if parsed:
                        receipts.append(parsed)
                    if raw_receipt is None:
                        inner = entry.get("receipt")
                        raw_receipt = (
                            inner.get("receipt")
                            if isinstance(inner, dict) and inner.get("receipt")
                            else None
                        )
    for parsed in receipts:
        for k, v in parsed.items():
            if merged.get(k) is None:
                merged[k] = v
        # The receipt's own `path` is the fallback receipt_path.
        if merged.get("receipt_path") is None:
            merged["receipt_path"] = parsed.get("receipt_path")

    # subject_kind defaults from the artifact suffix when unambiguous.
    kind = merged.get("subject_kind")
    if kind not in SUBJECT_KINDS:
        merged["subject_kind"] = _kind_from_artifact(merged.get("artifact_path"))

    card = {
        "kind": "result",
        "subject_kind": merged.get("subject_kind"),
        "artifact_path": merged.get("artifact_path"),
        "receipt_path": merged.get("receipt_path"),
        "report_path": merged.get("report_path"),
        "gate_result": merged.get("gate_result"),
        "summary": summary,
        # Deep-dive material (default-collapsed in the UI): raw receipts carry
        # the evidence chain; a perception-report-shaped receipt keeps its
        # reason + payload verbatim via raw_receipt.
        "receipts": receipts,
        "raw_receipt": raw_receipt,
    }

    # Minimum field set gate (Owner #6-2).
    card["degraded"] = any(not card.get(f) for f in _MIN_FIELDS)
    return card


def _kind_from_artifact(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    p = path.lower()
    if p.endswith((".mp4", ".mov", ".webm", ".m4v")):
        return "video"
    if p.endswith((".pptx", ".ppt", ".pdf", ".html", ".svg")):
        return "slide"
    if p.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        return "image"
    return None


def should_nudge_result_card(goal: Optional[dict[str, Any]]) -> bool:
    """Failure mode (Owner #6-1): a DONE goal that never emitted a result card
    AND was never nudged about it. Ask once, never block DONE, never auto-fill."""
    if not isinstance(goal, dict):
        return False
    if goal.get("state") != "DONE":
        return False
    if goal.get("result_card_emitted_at"):
        return False
    if goal.get("result_card_nudged_at"):
        return False
    return True
