"""Runtime configuration helper for the sample reporting utility."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class RuntimeConfig:
    strict_mode: bool
    max_rows: int


def load_config(env: dict[str, str] | None = None) -> RuntimeConfig:
    source = os.environ if env is None else env
    # BUG (doc-vs-code drift): README documents STRICT_MODE, not ENABLE_STRICT.
    strict_raw = source.get("ENABLE_STRICT", "0").strip().lower()
    strict_mode = strict_raw in {"1", "true", "yes"}
    max_rows = int(source.get("MAX_ROWS", "500"))
    return RuntimeConfig(strict_mode=strict_mode, max_rows=max_rows)
