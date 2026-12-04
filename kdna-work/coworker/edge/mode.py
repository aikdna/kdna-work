"""The one switch that turns the encrypted edge on -- and is off unless it is spelled exactly.

``KDNWORK_EDGE_MODE`` accepts one enabling value, ``sealed``. Everything else -- unset, empty,
``plain``, a typo, mixed case in an unexpected way -- is the development shape. The design's rule
is that the plaintext edge stays the default and that entering the sealed shape is an **explicit
configuration act** (section 2.1-4, E9), so "the operator meant to turn it on but typed it wrong"
must fail towards plaintext, which is what every caller of this module already handles.

The mode is read per call rather than cached at import: a test, or an operator restarting one
process, should not have to reason about which import happened first.
"""

from __future__ import annotations

import os
from typing import Mapping

#: The environment variable that selects the edge's shape.
EDGE_MODE_ENV = "KDNWORK_EDGE_MODE"

#: The development / self-hosted shape: today's plaintext frames, today's whitelist, today's codes.
EDGE_MODE_PLAIN = "plain"

#: The production shape: content-bearing frames are ciphertext and the relay routes without reading.
EDGE_MODE_SEALED = "sealed"

#: The two values, in the order the design names them.
EDGE_MODES = (EDGE_MODE_PLAIN, EDGE_MODE_SEALED)


def edge_mode(raw: str | None = None) -> str:
    """The mode in force: ``sealed`` only for the literal enabling value, otherwise ``plain``."""
    value = os.environ.get(EDGE_MODE_ENV, "") if raw is None else str(raw)
    return EDGE_MODE_SEALED if value.strip() == EDGE_MODE_SEALED else EDGE_MODE_PLAIN


def resolve_edge_mode(
    *,
    default: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve edge mode with an optional product-config default while keeping explicit env overrides authoritative.

    * If ``KDNWORK_EDGE_MODE`` is set (non-empty) in ``env`` (or ``os.environ``),
      it always wins via :func:`edge_mode`.
    * Otherwise, if ``default`` is provided (e.g. ``product.json`` ``companionEdge.defaultEdgeMode``),
      resolve it via :func:`edge_mode`.
    * Otherwise fall back to ``EDGE_MODE_PLAIN``.
    """
    env_map = os.environ if env is None else env
    raw_env = str(env_map.get(EDGE_MODE_ENV, "") or "").strip()
    if raw_env:
        return edge_mode(raw_env)
    if default is not None:
        return edge_mode(default)
    return EDGE_MODE_PLAIN


def sealed_enabled(raw: str | None = None) -> bool:
    """Whether the sealed edge is on."""
    return edge_mode(raw) == EDGE_MODE_SEALED


__all__ = [
    "EDGE_MODES",
    "EDGE_MODE_ENV",
    "EDGE_MODE_PLAIN",
    "EDGE_MODE_SEALED",
    "edge_mode",
    "resolve_edge_mode",
    "sealed_enabled",
]
