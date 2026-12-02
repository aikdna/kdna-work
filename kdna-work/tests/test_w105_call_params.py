"""**W41 · 输出上限与推理强度档位**（第 105 回合，2026-09-28）。

外部做法：`min(output, 32000)` 与默认 `medium`。**我们的选择**：两项**默认都不显式发**（＝今天的行为），
配了才发；上限**夹**在 [1,024, 64,000]；推理档位**只在能力表说支持时才发**。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from coworker.call_params import (OUTPUT_LIMIT_CEILING, OUTPUT_LIMIT_FLOOR, REASONING_BY_FAMILY,
                                  SMALL_MODEL_CANDIDATES, call_params, clamp_output_limit,
                                  reasoning_field_for)
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager


class _Cap(ProviderClient):
    def __init__(self) -> None:
        self.seen: dict = {}

    def complete(self, *, model, messages, tools=None, **settings):
        self.seen = settings
        return AssistantTurn(text="ok", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path: Path, name: str, **cfg):
    ws = tmp_path / name / "ws"
    (ws / ".coworker").mkdir(parents=True)
    if cfg:
        (ws / ".coworker" / "config.toml").write_text(
            "\n".join(f"{k} = {v}" for k, v in cfg.items()) + "\n", encoding="utf-8")
    # The scripted provider models DeepSeek's contract, including its lack of an effort knob.
    manager = SessionManager(
        workspace=ws, data_dir=tmp_path / name / "state", model="deepseek:deepseek-v4-flash",
    )
    return manager.get_engine(name, agent="cowork", workspace=str(ws))


# ── (a) 每次调用那一行真实输出 ──────────────────────────────────────────────


def test_default_arm_sends_nothing_explicit_and_says_so(tmp_path):
    engine = _engine(tmp_path, "default")
    provider = _Cap()
    engine.provider = provider

    async def go():
        async for _ in engine.run("hi"):
            pass

    asyncio.run(go())

    assert engine.last_call_params_line.startswith("[call params] max_tokens=provider-default")
    assert "reasoning=provider-default" in engine.last_call_params_line
    assert "max_tokens" not in provider.seen            # **默认不显式发** ⇒ 行为与今天逐字相同


def test_configured_limit_and_effort_are_sent_and_printed(tmp_path):
    engine = _engine(tmp_path, "configured", model_max_tokens=32000,
                     model_reasoning_effort='"high"')
    provider = _Cap()
    engine.provider = provider

    async def go():
        async for _ in engine.run("hi"):
            pass

    asyncio.run(go())

    assert provider.seen["max_tokens"] == 32000
    assert "max_tokens=32000" in engine.last_call_params_line
    assert "reasoning=unsupported" in engine.last_call_params_line   # deepseek **不支持** ⇒ 不发
    assert "reasoning_effort" not in provider.seen


# ── 上限的夹取（下限就是"不许阉割"）─────────────────────────────────────────


def test_output_limit_is_clamped_to_floor_and_ceiling():
    assert clamp_output_limit(64) == OUTPUT_LIMIT_FLOOR == 1_024      # **不许被调成"哑巴"**
    assert clamp_output_limit(999_999) == OUTPUT_LIMIT_CEILING == 64_000
    assert clamp_output_limit("nonsense") == 32_000                    # 非法值用默认
    params, line = call_params(provider="openai", max_tokens=64)
    assert params["max_tokens"] == 1_024 and "max_tokens=1024" in line


def test_negative_a_zero_or_none_never_means_zero_output():
    """**负向 A**：把上限设成 0／空 ⇒ 是"**不显式发**"（今天的行为），**不是"输出 0 token"**。"""

    for value in (0, None, "", "0"):
        params, line = call_params(provider="openai", max_tokens=value)
        assert "max_tokens" not in params and "provider-default" in line
        with pytest.raises(AssertionError):
            assert params.get("max_tokens") == 0          # **把 0 当成真上限 ⇒ 当场红**


# ── 推理档位只在能力表说支持时才发 ─────────────────────────────────────────


def test_reasoning_only_for_supported_families():
    params, line = call_params(provider="openai:gpt-5.6-sol", reasoning_effort="high")
    assert params["reasoning_effort"] == "high" and "reasoning=high" in line

    params, line = call_params(provider="deepseek:deepseek-v4-flash", reasoning_effort="high")
    assert "reasoning_effort" not in params and "unsupported" in line

    params, line = call_params(provider="anthropic:claude", reasoning_effort="high")
    assert "reasoning_effort" not in params and "thinking" in line   # anthropic 走 thinking 预算


def test_negative_b_no_reasoning_field_is_invented_for_unknown_families():
    """**负向 B**：能力表里没有的家族 ⇒ **不发、也不发明字段名**。"""

    assert reasoning_field_for("some-vendor-nobody-knows") is None
    params, line = call_params(provider="some-vendor-nobody-knows", reasoning_effort="low")
    assert params == {} and "reasoning=unsupported" in line
    with pytest.raises(AssertionError):
        assert "reasoning_effort" in params


def test_effort_is_normalized_and_the_table_is_small_and_explicit():
    assert set(REASONING_BY_FAMILY) == {"openai", "openai-compatible", "anthropic"}
    params, _line = call_params(provider="openai", reasoning_effort="banana")
    assert params["reasoning_effort"] == "medium"        # 非法档位退回默认，**不发怪值**


# ── (e) 工具集不因本件改变；小模型分工只登记 ────────────────────────────────


def test_tool_pool_is_untouched_and_small_model_list_is_registry_only(tmp_path):
    engine = _engine(tmp_path, "pool", model_max_tokens=32000)

    assert len(engine.registry.schemas()) == 97          # **一件不删**（含 W33 取回那件 ＋ find_symbol ＋ office_document）
    assert len(SMALL_MODEL_CANDIDATES) >= 3              # **只登记候选**（没有顶替主模型的活）
    assert all(isinstance(name, str) and isinstance(why, str)
               for name, why in SMALL_MODEL_CANDIDATES)
