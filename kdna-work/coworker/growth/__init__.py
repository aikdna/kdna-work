"""成长面 — the parts of the product that make it worth more the longer it is used."""

from .reflector import (
    GrowthConfig,
    ReflectionOutcome,
    TurnReflector,
    build_turn_digest,
    make_reflector,
    parse_reflection,
    policy_text_default,
)

__all__ = [
    "GrowthConfig",
    "ReflectionOutcome",
    "TurnReflector",
    "build_turn_digest",
    "make_reflector",
    "parse_reflection",
    "policy_text_default",
]
