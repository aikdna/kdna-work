"""授权阶梯 —— 一次批准 → 常设规则 → 白名单（阶段 17k / B8-A）。

模块边界与 ``coworker.risk`` 一样：**风险分类是权威输入，这里只决定"能不能升格"**，
真正的放行判决仍由 ``coworker.permissions.PermissionEngine.evaluate`` 那条唯一漏斗给出
（这个模块只提供漏斗里的一格，见 ``make_engine_resolver``）。
"""

from .ladder import (
    ACTION_RISK,
    DEFAULT_STANDING_MAX_USES,
    DEFAULT_STANDING_TTL_SECONDS,
    LADDER_FILENAME,
    MAX_RUNG,
    NO_EXPIRY,
    LadderDecisions,
    LadderError,
    LadderEvent,
    LadderRule,
    LadderStore,
    PromotionAllowed,
    PromotionRefusal,
    Rung,
    TargetedBinding,
    check_binding,
    ladder_event_shape_matches_project_stream,
    make_engine_resolver,
    promotable_rungs,
    rung_label,
    validate_promotion,
)

__all__ = [
    "ACTION_RISK",
    "DEFAULT_STANDING_MAX_USES",
    "DEFAULT_STANDING_TTL_SECONDS",
    "LADDER_FILENAME",
    "MAX_RUNG",
    "NO_EXPIRY",
    "LadderDecisions",
    "LadderError",
    "LadderEvent",
    "LadderRule",
    "LadderStore",
    "PromotionAllowed",
    "PromotionRefusal",
    "Rung",
    "TargetedBinding",
    "check_binding",
    "ladder_event_shape_matches_project_stream",
    "make_engine_resolver",
    "promotable_rungs",
    "rung_label",
    "validate_promotion",
]
