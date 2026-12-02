"""**subagent 并发硬上限**（第 71 回合，2026-09-27）。

改前（本件自测 + V2 读码）：``spawn_many`` 是**全量 ``asyncio.gather``**、工具 schema 里
``packages`` 只有 ``{"type": "array", "items": {}}``（**没有 ``maxItems``**）、预算只有**每个子代理
各自**的 ``max_tool_calls`` ⇒ **一次派生几十个 ＝ 同时跑几十个子引擎**。

本件落**一条机器闸门**：**同时在跑的子引擎 ≤ 上限，超出的排队**（不拒绝、不裁剪、不丢活）；
**默认 6 ＝ 先定值**，可配（环境变量 / ``config.toml: subagent_max_concurrency``，只认用户档）。

判据四组：
  ① **默认值与可配**：默认 6；环境变量与显式 ``reset`` 都改得动；读配置失败也**回落默认**
     （上限不许因为读不到配置而消失）。
  ② **读数**：请求 **12** 个（明显大于上限 6）⇒ **实际并发峰值 6**，**12 个全部照跑完**
     （排队＝一个都不丢）。
  ③ **负向 A**：把上限抬到 ≥ N（＝去掉这条界）⇒ **复现全量并发**（峰值 ＝ N ＝ 12）。
  ④ **负向 B**：3 个正当子代理、上限 6 ⇒ **峰值 3（照跑且仍然并发）**——上限**不许**把它们串行化掐死。
     另有一条：**单发路径与批量路径共用同一条闸门**（跨线程也算数）。

**零凭据**：全程 ScriptedProvider，不碰任何 key。
"""

from __future__ import annotations

import threading

import pytest

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.subagents.core import COMPLETED, SubagentStore
from coworker.subagents.runner import (
    DEFAULT_SUBAGENT_MAX_CONCURRENCY,
    SUBAGENT_GATE,
    SUBAGENT_MAX_CONCURRENCY_ENV,
    SubagentConcurrencyGate,
    SubagentRunner,
    _configured_max_concurrency,
)


class ScriptedProvider(ProviderClient):
    """每个孩子一轮文本就收工（确定性、零模型）。"""

    def __init__(self, turns):
        self._turns = list(turns)
        self._lock = threading.Lock()

    def complete(self, *, model, messages, tools=None, **settings):
        with self._lock:
            return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def _text_turn(text):
    return AssistantTurn(text=text, finish_reason="stop")


def _runner(tmp_path, provider):
    return SubagentRunner(
        workspace=tmp_path / "ws",
        provider=provider,
        model="stub-model",
        store=SubagentStore(tmp_path / "ws"),
    )


@pytest.fixture(autouse=True)
def _restore_gate(monkeypatch):
    """每条用例前后都把全局闸门恢复成"默认"——免得一条用例的上限污染别的。"""
    monkeypatch.delenv(SUBAGENT_MAX_CONCURRENCY_ENV, raising=False)
    SUBAGENT_GATE.reset()
    yield
    SUBAGENT_GATE.reset()


def _run_batch(tmp_path, n, limit):
    """跑一个 n 个包的批量（上限＝limit），返回 (结果, 闸门峰值)。"""
    (tmp_path / "ws").mkdir(exist_ok=True)
    SUBAGENT_GATE.reset(limit)
    provider = ScriptedProvider([_text_turn(f"report {i}") for i in range(n)])
    runner = _runner(tmp_path, provider)
    result = runner.spawn_many([{"description": f"task {i}"} for i in range(n)])
    return result, SUBAGENT_GATE.peak


# ── ① 默认值 ＋ 可配 ────────────────────────────────────────────────────────────


def test_default_limit_is_six_and_is_configurable(tmp_path, monkeypatch):
    """**默认 6（先定值）**；环境变量与显式重配都改得动；读不到配置 ⇒ **回落默认**（不是没有上限）。"""
    assert DEFAULT_SUBAGENT_MAX_CONCURRENCY == 6
    assert SubagentConcurrencyGate().limit == 6              # 不给参数 ⇒ 默认
    assert SubagentConcurrencyGate(3).limit == 3             # 显式
    monkeypatch.setenv(SUBAGENT_MAX_CONCURRENCY_ENV, "2")
    assert _configured_max_concurrency() == 2                # 环境变量优先
    assert SubagentConcurrencyGate().limit == 2


def test_config_field_exists_and_is_user_global_only():
    """`config.toml: subagent_max_concurrency` 在用户档里，**仓库配置不许把它调宽**。"""
    from coworker.config import Config, _FIELDS, _GLOBAL_ONLY_FIELDS

    assert Config().subagent_max_concurrency == 6
    assert "subagent_max_concurrency" in _FIELDS
    assert "subagent_max_concurrency" in _GLOBAL_ONLY_FIELDS


# ── ② 读数：N 明显大于上限 ─────────────────────────────────────────────────────


def test_twelve_requested_with_limit_six_peaks_at_six_and_all_finish(tmp_path):
    """**请求 12 个、上限 6** ⇒ 实际并发峰值 **6**；12 个**全部** COMPLETED（排队＝一个不丢）。"""
    result, peak = _run_batch(tmp_path, n=12, limit=6)

    assert result["ok"], result
    assert [r["state"] for r in result["records"]] == [COMPLETED] * 12
    assert peak == 6, f"峰值应当被钉在 6，实际 {peak}"
    assert len(result["records"]) == 12


def test_requesting_far_more_than_the_limit_still_peaks_at_the_limit(tmp_path):
    """20 个、上限 4 ⇒ 峰值 4（上限是"同时跑几个"，不是"你能要几个"）。

    ⚠️ 这一条同时是**死锁回归**：实现若用 ``asyncio.to_thread(gate.acquire)`` 占着该循环的
    默认执行器线程等槽，20 个孩子会把执行器占满、拿到槽的那 4 个反而拿不到线程跑自己的回合
    ⇒ **整条用例挂死**（第 71 回合实测就是卡在这里）。批量路径必须用 ``acquire_async``。
    """
    result, peak = _run_batch(tmp_path, n=20, limit=4)
    assert result["ok"] and len(result["records"]) == 20
    assert peak == 4, f"峰值应当被钉在 4，实际 {peak}"


# ── ③ 负向 A：把上限去掉 ⇒ 复现全量并发 ───────────────────────────────────────


def test_negative_a_without_the_cap_every_child_runs_at_once(tmp_path):
    """**负向 A**：上限抬到 ≥ N（＝这条界不存在）⇒ **峰值 ＝ N**（今天的全量并发形状）。"""
    _result, peak = _run_batch(tmp_path, n=12, limit=12)
    assert peak == 12, f"去掉上限后应当全量并发（12），实际 {peak}"


# ── ④ 负向 B：合法的小并发不许被掐死 ─────────────────────────────────────────


def test_negative_b_small_legitimate_concurrency_still_runs_in_parallel(tmp_path):
    """**负向 B**：3 个正当子代理、上限 6 ⇒ **峰值 3**（照跑、而且**是并发跑的**）。"""
    result, peak = _run_batch(tmp_path, n=3, limit=6)
    assert result["ok"] and [r["state"] for r in result["records"]] == [COMPLETED] * 3
    assert peak == 3, f"3 个正当子代理必须同时跑，实际峰值 {peak}"


def test_single_spawns_share_the_same_gate_across_threads(tmp_path):
    """单发路径与批量路径**共用同一条闸门**：两个线程各 `spawn()`、上限 1 ⇒ 峰值 1（排队）。"""
    (tmp_path / "ws").mkdir(exist_ok=True)
    SUBAGENT_GATE.reset(1)
    provider = ScriptedProvider([_text_turn("a"), _text_turn("b")])
    runner = _runner(tmp_path, provider)
    errors: list[BaseException] = []

    def one(i: int) -> None:
        try:
            runner.spawn({"description": f"single {i}"})
        except BaseException as exc:  # noqa: BLE001 — 线程里的异常要带回主线程断言
            errors.append(exc)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert not errors, errors
    assert SUBAGENT_GATE.peak == 1, f"上限 1 ⇒ 峰值必须是 1，实际 {SUBAGENT_GATE.peak}"
    assert len(list((tmp_path / "ws" / ".coworker" / "subagents").glob("*.json"))) == 2


def test_the_batch_path_never_blocks_the_event_loop(tmp_path):
    """批量路径**不占线程、不阻塞循环地排队**：4 个包、上限 2 ⇒ 能跑完（阻塞式等待会挂死）。"""
    result, peak = _run_batch(tmp_path, n=4, limit=2)
    assert result["ok"] and len(result["records"]) == 4
    assert peak == 2
