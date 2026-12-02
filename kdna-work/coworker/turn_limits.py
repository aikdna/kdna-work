"""**W36 · 资源型硬闸 ＋ 每步落盘 ＋ 结构化退出**——第 95 回合，2026-09-28。

**要解决的问题**（本件"先量"读数见 `bench/harness-parity/turn_budget_census.py`）：
我们现有的三层停手**全是"有没有进展"型**（`repeated_failure_same_target`／`no_progress_same_tool`／
`attempt_rounds_exceeded`）——**它们只在"卡住"时停，卡不住就一直烧**；**没有成本上限、没有墙钟上限、
没有连续格式错误上限、没有每步落盘**。外部做法（顾问实看 mini-swe-agent `agents/default.py`）＝**四条硬闸**：
`step_limit`／`cost_limit=3.0`／`wall_time_limit_seconds`／`max_consecutive_format_errors=3`，
**每步 `save()` 落盘**，**退出是一等公民**（`role="exit"` ＋ `exit_status`），
并把 `n_model_calls`／`model_cost`／`elapsed_seconds` **回给模型看**。

**本模块只做三件事**：**记账**（`TurnBudget`）／**落盘**（`StepTrace`）／**报出稳定 code**。
**闸的开关与阈值都不在这里定**——由 `config` 传进来；**`0` ＝ 关**（默认全关 ⇒ 行为逐字不变）。

**⚠️ 与既有三层停手的关系**：**并列，不合并、不改语义**。四条闸各自独立判定；谁先到谁先收口，
`stop_code` 不同 ⇒ 账上分得清"卡住停的"与"限额停的"。
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# --------------------------------------------------------------------------- #
# **预登记常数**（第 95 回合，**先落盘后跑**）
# --------------------------------------------------------------------------- #
#: 抄自 mini-swe-agent 的**原值**（外部经验值，**不是我们测出来的最优**）。
LIMIT_COST_USD = 3.0
LIMIT_FORMAT_ERRORS = 3

#: **我给的"建议默认值"**（本件只建议、不翻；**默认档由指挥裁**）——依据＝本件量到的现状：
#: 一批 7 条真跑里**单任务墙钟最大 30.7 s、步数最大 18**（`turn_budget_census.py`）；
#: 既有"总尝试轮数"K＝40。⇒ 建议墙钟 **900 s**（一条真活的量级，不是一次补测的量级）、
#: 步数 **40**（与 K 同量级：K 管"有没有进展"，步数管"绝对别超"）。
SUGGESTED_WALL_SECONDS = 900.0
SUGGESTED_STEP_LIMIT = 40

#: **四类退出的稳定 code**（结构化退出的 `stop_code`；只许加，不许改已有值）。
STOP_CODE_COST = "cost_limit_exceeded"
STOP_CODE_WALL = "wall_time_exceeded"
STOP_CODE_STEP = "step_limit_exceeded"
STOP_CODE_FORMAT = "repeat_format_error"
#: 兜底 token 上限（未命中价目表时生效）与会话累计成本上限的稳定 code。
STOP_CODE_TOKEN = "token_limit_exceeded"
STOP_CODE_SESSION_COST = "session_cost_limit_exceeded"
STOP_CODES: tuple[str, ...] = (STOP_CODE_COST, STOP_CODE_WALL, STOP_CODE_STEP, STOP_CODE_FORMAT)
ALL_STOP_CODES: tuple[str, ...] = (*STOP_CODES, STOP_CODE_TOKEN, STOP_CODE_SESSION_COST)
#: 只有这一个值代表"跑完了"。**上游任何地方都不许把 `stop_code` 读成 `completed`**——
#: 这条判据由 `is_completed()` 统一提供（第 100 回合，顾问硬条件 (iii)）。
COMPLETED_STATUS = "completed"


def is_completed(status: Any) -> bool:
    """**唯一的"跑完了"判据**：`status == "completed"`（其余**一律不算完成**）。

    为什么要有它：四条闸收口时会带一个稳定 `stop_code`（`step_limit_exceeded` 等），
    上游若写成 `if status:`／`if status != "error":` 就会把"被闸停住"读成"完成"。
    """

    return str(status or "") == COMPLETED_STATUS


#: 宽松档的**默认值**（第 100 回合翻默认用；与 `config.py` 同源）。
LOOSE_STEP_LIMIT = 100
LOOSE_WALL_SECONDS = 3600.0
LOOSE_FORMAT_ERRORS = 3
LOOSE_COST_USD = 3.0
#: 未命中价目表时的保守 token 兜底上限（单轮总 token 数）与会话级累计成本上限。
DEFAULT_TURN_TOKEN_LIMIT = 400_000
LOOSE_TOKEN_LIMIT = DEFAULT_TURN_TOKEN_LIMIT
DEFAULT_SESSION_COST_LIMIT_USD = 10.0


def _clamp_nonneg_float(value: Any) -> float:
    """Clamp negative, boolean, NaN, infinite, or overflowing values to 0.0 (disabled)."""
    if isinstance(value, bool):
        return 0.0
    try:
        v = float(value or 0.0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(v) or v <= 0.0:
        return 0.0
    return v


def _clamp_nonneg_int(value: Any) -> int:
    """Clamp negative, boolean, NaN, or infinite values to 0 (disabled)."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    try:
        f = float(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(f) or f <= 0.0:
        return 0
    return int(f)


def _scale_int_safe(value: int, factor: float) -> int:
    """Multiply non-negative int by float ``factor`` without risking ``OverflowError``."""
    if value <= 0 or not math.isfinite(factor) or factor <= 0.0:
        return 0
    try:
        scaled = value * factor
    except OverflowError:
        denom = max(1, int(round(1.0 / factor))) if factor < 1.0 else 1
        return value // denom
    if not math.isfinite(scaled) or scaled <= 0.0:
        return 0
    return int(scaled)


def _tokens_of(usage: Any) -> dict[str, int]:
    """`TokenUsage`（或任何等价物）⇒ 四个非负计数；取不到或负数/非有限数归 0（**不猜、不倒扣**）。"""

    return {
        "input": _clamp_nonneg_int(getattr(usage, "input", 0)),
        "output": _clamp_nonneg_int(getattr(usage, "output", 0)),
        "cache_read": _clamp_nonneg_int(getattr(usage, "cache_read", 0)),
        "cache_write": _clamp_nonneg_int(getattr(usage, "cache_write", 0)),
    }


@dataclass
class TurnBudget:
    """**一轮之内**的资源账：模型调用数／成本／墙钟／连续格式错误。

    **`0` ＝ 那一条闸关着**（默认）⇒ `exceeded()` 永远返回 `None`，行为与今天逐字相同。
    """

    cost_limit_usd: float = 0.0
    wall_seconds: float = 0.0
    step_limit: int = 0
    format_error_limit: int = 0
    turn_token_limit: int = 0              # 无价目表命中时的单轮总 token 兜底上限（0 = 关）
    session_cost_limit_usd: float = 0.0    # 跨轮会话累计成本上限（0 = 关）
    price: Any = None                      # `usage.Price` 或 None（**没有价目表 ⇒ 成本不可知**）
    clock: Any = time.monotonic
    #: ⚠️ **`None` ≠ `0.0`**：假表可以正好从 0 开始 ⇒ 用真值判断会把"刚开始"当成"没开账"
    #: （第 95 件写测试时抓到的**真 bug**：`if self.started_at` 会让 elapsed 恒为 0）。
    started_at: Optional[float] = None
    model_calls: int = 0
    cost_usd: float = 0.0
    cost_known: bool = False
    consecutive_format_errors: int = 0
    tokens: dict[str, int] = field(default_factory=lambda: {"input": 0, "output": 0,
                                                            "cache_read": 0, "cache_write": 0})
    #: 跨轮持久的会话级累计读数（`start()` 重置单轮账时不清空）。
    session_cost_usd: float = 0.0
    session_tokens: int = 0

    def __post_init__(self) -> None:
        self.cost_limit_usd = _clamp_nonneg_float(self.cost_limit_usd)
        self.wall_seconds = _clamp_nonneg_float(self.wall_seconds)
        self.step_limit = _clamp_nonneg_int(self.step_limit)
        self.format_error_limit = _clamp_nonneg_int(self.format_error_limit)
        self.turn_token_limit = _clamp_nonneg_int(self.turn_token_limit)
        self.session_cost_limit_usd = _clamp_nonneg_float(self.session_cost_limit_usd)
        self.cost_usd = _clamp_nonneg_float(self.cost_usd)
        self.session_cost_usd = _clamp_nonneg_float(self.session_cost_usd)
        self.session_tokens = _clamp_nonneg_int(self.session_tokens)
        self.cost_known = self.price is not None

    # -- lifecycle ---------------------------------------------------------- #
    def start(self) -> None:
        self.started_at = float(self.clock())
        self.model_calls = 0
        self.cost_usd = 0.0
        self.consecutive_format_errors = 0
        self.tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        self.cost_known = self.price is not None

    @property
    def enabled(self) -> bool:
        """任意一条资源闸开着 ⇒ 才把运行读数回给模型（否则提示逐字不变）。"""

        return bool(
            self.cost_limit_usd > 0.0
            or self.wall_seconds > 0.0
            or self.step_limit > 0
            or self.format_error_limit > 0
            or self.turn_token_limit > 0
            or self.session_cost_limit_usd > 0.0
        )

    @property
    def total_tokens(self) -> int:
        """本轮累计总 token 数（input + output + cache_read + cache_write）。"""
        return sum(_clamp_nonneg_int(v) for v in self.tokens.values())

    def elapsed(self) -> float:
        if self.started_at is None:
            return 0.0
        return max(0.0, float(self.clock()) - float(self.started_at))

    # -- session-level cumulative cost tracking ----------------------------- #
    def add_session_cost(self, delta_usd: float) -> float:
        """向会话级累计成本累加一笔正向费用（例如子代理或外部调用的开销）。"""
        amount = _clamp_nonneg_float(delta_usd)
        if amount > 0.0:
            self.session_cost_usd += amount
        return self.session_cost_usd

    def sync_session_cost(self, session_cost_usd: float) -> float:
        """与宿主引擎的会话级累计成本单调对齐（取两者较大值，避免回退）。"""
        value = _clamp_nonneg_float(session_cost_usd)
        if value > self.session_cost_usd:
            self.session_cost_usd = value
        return self.session_cost_usd

    def reset_session_cost(self) -> None:
        """显式清零会话级累计成本（仅用于测试或用户显式重置）。"""
        self.session_cost_usd = 0.0
        self.session_tokens = 0

    def _effective_session_cost(self, override: Optional[float] = None) -> float:
        if override is None:
            return self.session_cost_usd
        return max(self.session_cost_usd, _clamp_nonneg_float(override))

    # -- accounting --------------------------------------------------------- #
    def note_model_call(
        self,
        usage: Any = None,
        *,
        price_override: Any = None,
        price_known: Optional[bool] = None,
    ) -> float:
        """记一次模型调用（更新本轮与会话累计 token / 成本），返回本次增量美元开销。

        支持按当次 ``call_model`` 传入 ``price_override``（双模型路由下按实际模型计费，
        避免 Worker 仍按 Lead 高价虚计）；``price_known=False`` 显式标明该次模型无价目表。
        """
        self.model_calls += 1
        if usage is None:
            return 0.0
        counts = _tokens_of(usage)
        call_tokens = 0
        for key, value in counts.items():
            self.tokens[key] = self.tokens.get(key, 0) + value
            call_tokens += value
        self.session_tokens += call_tokens
        if price_known is False:
            self.cost_known = False
            return 0.0
        effective_price = price_override if price_override is not None else self.price
        if effective_price is None:
            self.cost_known = False
            return 0.0
        if price_override is not None and self.model_calls == 1:
            self.cost_known = True
        try:
            delta = float(
                effective_price.cost_usd(
                    input_tokens=counts["input"],
                    output_tokens=counts["output"],
                    cache_read=counts["cache_read"],
                    cache_write=counts["cache_write"],
                )
            )
            if not math.isfinite(delta) or delta < 0.0:
                self.cost_known = False
                return 0.0
            if delta > 0.0:
                self.cost_usd += delta
                self.session_cost_usd += delta
            return delta
        except Exception:  # noqa: BLE001 — 价目表坏了＝成本不可知，**不许**弄坏一轮
            self.cost_known = False
            return 0.0

    def note_format_error(self) -> None:
        self.consecutive_format_errors += 1

    def note_progress(self) -> None:
        """这一轮**格式没坏** ⇒ 连续计数清零（"连续"就是连续）。"""

        self.consecutive_format_errors = 0

    # -- the gate ----------------------------------------------------------- #
    def exceeded(
        self,
        *,
        steps: int = 0,
        session_cost_usd: Optional[float] = None,
    ) -> Optional[tuple[str, dict[str, Any]]]:
        """返回 `(stop_code, detail)`；没到就 `None`。
        **判定顺序＝墙钟→单轮成本→会话累计成本→无价表 token 兜底→步数→格式错误**。"""

        if self.wall_seconds > 0.0 and self.elapsed() >= self.wall_seconds:
            return STOP_CODE_WALL, {
                "elapsed_seconds": round(self.elapsed(), 3),
                "limit_seconds": self.wall_seconds,
            }
        eff_session_cost = self._effective_session_cost(session_cost_usd)
        if self.cost_limit_usd > 0.0 and self.cost_known and self.cost_usd >= self.cost_limit_usd:
            return STOP_CODE_COST, {
                "cost_usd": round(self.cost_usd, 6),
                "limit_usd": self.cost_limit_usd,
                "session_cost_usd": round(eff_session_cost, 6),
                "model_calls": self.model_calls,
            }
        if self.session_cost_limit_usd > 0.0 and eff_session_cost >= self.session_cost_limit_usd:
            return STOP_CODE_SESSION_COST, {
                "session_cost_usd": round(eff_session_cost, 6),
                "limit_usd": self.session_cost_limit_usd,
                "turn_cost_usd": round(self.cost_usd, 6) if self.cost_known else None,
                "model_calls": self.model_calls,
            }
        if (
            self.turn_token_limit > 0
            and not self.cost_known
            and self.total_tokens >= self.turn_token_limit
        ):
            return STOP_CODE_TOKEN, {
                "total_tokens": self.total_tokens,
                "limit_tokens": self.turn_token_limit,
                "tokens": dict(self.tokens),
                "model_calls": self.model_calls,
            }
        if self.step_limit > 0 and steps >= self.step_limit:
            return STOP_CODE_STEP, {"steps": steps, "limit": self.step_limit}
        if self.format_error_limit > 0 and self.consecutive_format_errors >= self.format_error_limit:
            return STOP_CODE_FORMAT, {
                "consecutive": self.consecutive_format_errors,
                "limit": self.format_error_limit,
            }
        return None

    def detail(self) -> dict[str, Any]:
        """**回给模型的运行读数**（也是退出记录的一部分）。"""

        return {
            "n_model_calls": self.model_calls,
            "model_cost_usd": round(self.cost_usd, 6) if self.cost_known else None,
            "session_cost_usd": round(self.session_cost_usd, 6),
            "cost_known": self.cost_known,
            "elapsed_seconds": round(self.elapsed(), 3),
            "consecutive_format_errors": self.consecutive_format_errors,
            "tokens": dict(self.tokens),
            "total_tokens": self.total_tokens,
            "session_tokens": self.session_tokens,
            "limits": {
                "cost_limit_usd": self.cost_limit_usd,
                "session_cost_limit_usd": self.session_cost_limit_usd,
                "turn_token_limit": self.turn_token_limit,
                "wall_seconds": self.wall_seconds,
                "step_limit": self.step_limit,
                "format_error_limit": self.format_error_limit,
            },
        }

    def runtime_note(self) -> str:
        """**给模型看的那一行**（放进每请求的 `<system-context>` 尾巴）。

        **只在有闸开着时才生成**（`enabled`）⇒ 没开的时候提示**逐字不变**。
        """

        if not self.enabled:
            return ""
        cost = f"${self.cost_usd:.4f}" if self.cost_known else "unknown (no price table)"
        bits = [
            f"this turn so far: {self.model_calls} model calls, cost {cost}, "
            f"{self.elapsed():.1f}s elapsed"
        ]
        if self.cost_limit_usd:
            bits.append(f"cost limit ${self.cost_limit_usd:.2f}")
        if self.session_cost_limit_usd:
            bits.append(
                f"session cost ${self.session_cost_usd:.4f} / ${self.session_cost_limit_usd:.2f}"
            )
        if self.turn_token_limit and not self.cost_known:
            bits.append(
                f"token fallback {self.total_tokens:,} / {self.turn_token_limit:,}"
            )
        if self.wall_seconds:
            bits.append(f"wall-clock limit {self.wall_seconds:.0f}s")
        if self.step_limit:
            bits.append(f"step limit {self.step_limit}")
        if self.format_error_limit:
            bits.append(f"consecutive malformed-call limit {self.format_error_limit}")
        return "runtime budget — " + "; ".join(bits) + "."

    def tighten(self, *, factor: float = 0.5, floor_steps: int = 10,
                floor_wall: float = 60.0, floor_tokens: int = 50_000) -> dict[str, Any]:
        """**不健康时自动收紧**（第 100 回合，顾问硬条件 (ii)）：把上限按 `factor` 收一档。

        **留下前后对照**（调用方把它写进审计与退出记录）⇒ **收紧也是留痕的**。
        **下限**是刻意的：收紧不许把闸收到"正常任务都跑不动"。
        """

        before = {
            "cost_limit_usd": self.cost_limit_usd,
            "session_cost_limit_usd": self.session_cost_limit_usd,
            "turn_token_limit": self.turn_token_limit,
            "wall_seconds": self.wall_seconds,
            "step_limit": self.step_limit,
            "format_error_limit": self.format_error_limit,
        }
        if self.step_limit:
            self.step_limit = max(floor_steps, _scale_int_safe(self.step_limit, factor))
        if self.wall_seconds:
            self.wall_seconds = max(floor_wall, _clamp_nonneg_float(self.wall_seconds) * factor)
        if self.cost_limit_usd:
            self.cost_limit_usd = _clamp_nonneg_float(self.cost_limit_usd) * factor
        if self.session_cost_limit_usd:
            self.session_cost_limit_usd = max(
                _clamp_nonneg_float(self.cost_limit_usd),
                _clamp_nonneg_float(self.session_cost_limit_usd) * factor,
            )
        if self.turn_token_limit:
            self.turn_token_limit = max(
                floor_tokens, _scale_int_safe(self.turn_token_limit, factor)
            )
        after = {
            "cost_limit_usd": self.cost_limit_usd,
            "session_cost_limit_usd": self.session_cost_limit_usd,
            "turn_token_limit": self.turn_token_limit,
            "wall_seconds": self.wall_seconds,
            "step_limit": self.step_limit,
            "format_error_limit": self.format_error_limit,
        }
        return {"before": before, "after": after, "factor": factor}


class StepTrace:
    """**每步落盘**（append-only JSONL）：一轮里每一步都写一行 ⇒ **轨迹可回放**。

    **fail-safe**：写不进去**不许弄坏这一轮**（吞掉异常，只记 `failed` 计数）。
    """

    def __init__(self, path: Optional[str | Path]) -> None:
        self.path = Path(path) if path else None
        self.failed = 0

    @property
    def enabled(self) -> bool:
        return self.path is not None

    def append(self, record: dict[str, Any]) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        except Exception:  # noqa: BLE001 — 落盘失败不许弄坏这一轮
            self.failed += 1

    @staticmethod
    def replay(path: str | Path) -> list[dict[str, Any]]:
        """**回放**：把轨迹读回来（一行一条）。坏行跳过，不静默改内容。"""

        rows: list[dict[str, Any]] = []
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return rows
