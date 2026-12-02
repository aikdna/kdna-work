"""KDNA judgment-in-work signals: an honest evidence loop, not a quality claim.

Wave 8 (the judgment->work flywheel's closing arc). The creation pipeline ends
with an asset injected into real work; this module closes the loop by recording
whether it helped — as *claimant-scoped raw evidence* (kdna work is the named
claimant), never as built-in KDNA quality metadata.

Constitution-compatible framing (hard constraints):
  - Signals contain NO task content and NO user data — only the asset
    coordinate, a three-state outcome, a source classification, and a
    timestamp. There is deliberately no free-text field, so nothing sensitive
    can leak through this channel by construction.
  - Opt-in and OFF by default; local-only JSONL storage; nothing is uploaded.
  - host_reported (the user clicked a button) and observed (future host-side
    instrumentation) are recorded as separate source classes — the old
    kdnawork honesty discipline.
  - The summary is "your local usage record", never "an official KDNA quality
    score". kdna-eval replay (W8.3) consumes the export as claimant input.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional

_VALID_OUTCOMES = ("helped", "neutral", "hindered")
_VALID_SOURCES = ("user_reported", "observed")
_MAX_SIGNALS = 10_000  # rotation guard: keep the newest half when exceeded


class SignalStore:
    """Local JSONL signal log with an explicit opt-in gate."""

    def __init__(self, root: Path):
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)
        self._log = self._root / "signals.jsonl"
        self._gate = self._root / "signals.enabled"

    # -- opt-in gate -------------------------------------------------------- #

    def enabled(self) -> bool:
        try:
            return self._gate.read_text(encoding="utf-8").strip() == "1"
        except OSError:
            return False

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        self._gate.write_text("1" if enabled else "0", encoding="utf-8")
        return {"ok": True, "enabled": enabled}

    # -- recording ------------------------------------------------------------ #

    def record(
        self,
        asset_id: str,
        outcome: str,
        source: str = "user_reported",
        asset_version: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        if not self.enabled():
            return {
                "ok": False,
                "error": "signals_disabled",
                "note": "使用信号默认关闭 — 请先在设置中开启（opt-in，仅本地存储）。",
            }
        asset_id = asset_id.strip()
        if not asset_id:
            return {"ok": False, "error": "asset_id_required"}
        if outcome not in _VALID_OUTCOMES:
            return {"ok": False, "error": f"invalid_outcome: must be one of {_VALID_OUTCOMES}"}
        if source not in _VALID_SOURCES:
            return {"ok": False, "error": f"invalid_source: must be one of {_VALID_SOURCES}"}
        signal = {
            "asset_id": asset_id,
            "asset_version": asset_version.strip()[:40],
            "outcome": outcome,
            "source": source,
            "session_id": session_id.strip()[:80],
            "ts": int(time.time()),
        }
        with self._log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(signal, ensure_ascii=False) + "\n")
        self._rotate_if_needed()
        return {"ok": True, "recorded": signal}

    def _rotate_if_needed(self) -> None:
        signals = self._read_all()
        if len(signals) > _MAX_SIGNALS:
            keep = signals[_MAX_SIGNALS // 2 :]
            self._log.write_text(
                "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in keep),
                encoding="utf-8",
            )

    # -- reading -------------------------------------------------------------- #

    def _read_all(self) -> list[dict[str, Any]]:
        try:
            lines = self._log.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out: list[dict[str, Any]] = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue  # a corrupt line never breaks the log
            if isinstance(obj, dict) and "asset_id" in obj and "outcome" in obj:
                out.append(obj)
        return out

    def summary(self, asset_id: Optional[str] = None) -> dict[str, Any]:
        """Aggregate per-asset usage evidence. Returns raw distributions — the
        caller presents them as local usage records, not quality scores."""
        signals = self._read_all()
        if asset_id:
            signals = [s for s in signals if s.get("asset_id") == asset_id]
        per_asset: dict[str, dict[str, Any]] = {}
        for s in signals:
            entry = per_asset.setdefault(
                s["asset_id"],
                {"asset_id": s["asset_id"], "total": 0,
                 "helped": 0, "neutral": 0, "hindered": 0,
                 "user_reported": 0, "observed": 0,
                 "first_ts": None, "last_ts": None},
            )
            entry["total"] += 1
            if s["outcome"] in _VALID_OUTCOMES:
                entry[s["outcome"]] += 1
            if s.get("source") in _VALID_SOURCES:
                entry[s["source"]] += 1
            ts = s.get("ts")
            if isinstance(ts, int):
                entry["first_ts"] = ts if entry["first_ts"] is None else min(entry["first_ts"], ts)
                entry["last_ts"] = ts if entry["last_ts"] is None else max(entry["last_ts"], ts)
        assets = sorted(per_asset.values(), key=lambda e: e["total"], reverse=True)
        return {
            "ok": True,
            "enabled": self.enabled(),
            "total_signals": len(signals),
            "assets": assets,
            "framing": "local_usage_record_not_quality_score",
        }

    def export(self) -> dict[str, Any]:
        """Full signal export — the claimant-scoped input for kdna-eval replay."""
        signals = self._read_all()
        return {
            "ok": True,
            "claimant": "kdna-work",
            "signal_count": len(signals),
            "signals": signals,
        }
