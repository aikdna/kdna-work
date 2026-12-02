"""Small title models use the foreground destination and fall back within it on failure."""

from __future__ import annotations

import asyncio

from coworker.config import Config
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ProviderRouter
from coworker.providers.ollama_provider import OllamaProvider
from coworker.providers.openai_provider import OpenAIProvider
from coworker.server.manager import SessionManager

MAIN = "deepseek:deepseek-v4-flash"
SMALL = "deepseek:fixture-small"
LOCAL = "ollama:qwen3.5:4b"


class _RecordingProvider(ProviderClient):
    """把每次调用记下来；可以按模型名制造"挂了"／"返回空"。"""

    def __init__(self, *, fail_models=(), empty_models=()) -> None:
        self.calls: list[dict] = []
        self.fail_models = set(fail_models)
        self.empty_models = set(empty_models)

    def complete(self, *, model, messages, **settings):
        self.calls.append({"model": model, "messages": messages, "settings": settings})
        if model in self.fail_models:
            raise RuntimeError("edge model down")
        text = "" if model in self.empty_models else "小模型给的标题"
        return AssistantTurn(text=text, finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


class _FakeEngine:
    def __init__(self, provider, *, model=MAIN, small_model="") -> None:
        self.provider = ProviderRouter()
        deepseek = OpenAIProvider(api_key="fixture-key", base_url="http://127.0.0.1:1/v1")
        ollama = OllamaProvider(base_url="http://127.0.0.1:2")
        deepseek.complete = lambda *, model, **kwargs: provider.complete(model=f"deepseek:{model}", **kwargs)
        ollama.complete = lambda *, model, **kwargs: provider.complete(model=f"ollama:{model}", **kwargs)
        self.provider._clients.update(deepseek=deepseek, ollama=ollama)
        self.model = model
        self.small_model = small_model
        self.audit_context = {}
        self.usage_employee = ""
        self.agent_name = ""


def _manager(tmp_path) -> SessionManager:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return SessionManager(workspace=ws, data_dir=tmp_path / "state")


def _title(manager, engine) -> None:
    asyncio.run(manager._generate_autotitle("s-w168", engine, "帮我把课程改成 6 讲"))


# ── ① 默认关 ⇒ 逐字回到今天 ────────────────────────────────────────────────


def test_default_is_off_and_the_edge_call_still_uses_the_main_model(tmp_path):
    assert Config().small_model == ""                      # **默认空**（一键关就是它）
    provider = _RecordingProvider()
    _title(_manager(tmp_path), _FakeEngine(provider, small_model=""))

    assert [c["model"] for c in provider.calls] == [MAIN]  # **只一次，且是主模型**
    # **请求形状逐字不变**：温度／上限／effort 与今天一致。
    settings = provider.calls[0]["settings"]
    assert settings["temperature"] == 0.2 and settings["max_tokens"] == 64
    assert settings["reasoning_effort"] == "none"


def test_empty_small_model_is_the_one_key_off(tmp_path):
    """**一键关读数**：`small_model=""` 与"不传这个字段"**同一条路**（都走主模型）。"""

    p_default, p_empty = _RecordingProvider(), _RecordingProvider()
    m = _manager(tmp_path)
    _title(m, _FakeEngine(p_default))                      # 不传 ⇒ 默认
    _title(m, _FakeEngine(p_empty, small_model=""))        # 显式空
    assert p_default.calls == p_empty.calls                # **逐字相同**


# ── ② 配了 ⇒ 边角活走第二模型 ──────────────────────────────────────────────


def test_edge_task_goes_to_the_small_model(tmp_path):
    provider = _RecordingProvider()
    _title(_manager(tmp_path), _FakeEngine(provider, small_model=SMALL))

    assert [c["model"] for c in provider.calls] == [SMALL]  # **标题那条走出去了**
    # 提示与请求形状**没变**（换的只是 model 这一个字符串）。
    assert provider.calls[0]["messages"][0]["role"] == "system"
    assert provider.calls[0]["messages"][1]["content"] == "帮我把课程改成 6 讲"
    assert provider.calls[0]["settings"]["max_tokens"] == 64


def test_small_model_equal_to_main_does_not_double_call(tmp_path):
    provider = _RecordingProvider()
    _title(_manager(tmp_path), _FakeEngine(provider, small_model=MAIN))
    assert [c["model"] for c in provider.calls] == [MAIN]   # **不重复**


def test_another_provider_profile_is_not_a_title_destination(tmp_path):
    provider = _RecordingProvider()
    _title(_manager(tmp_path), _FakeEngine(provider, model=LOCAL, small_model=SMALL))
    assert [call["model"] for call in provider.calls] == [LOCAL]


def test_a_second_local_model_can_share_the_foreground_destination(tmp_path):
    provider = _RecordingProvider()
    small = "ollama:qwen3.5:2b"
    _title(_manager(tmp_path), _FakeEngine(provider, model=LOCAL, small_model=small))
    assert [call["model"] for call in provider.calls] == [small]


# ── ③④ 负向：边角模型失败 ⇒ **显式回落主模型**（不许静默降质）─────────────


def test_negative_edge_model_down_falls_back_to_the_main_model(tmp_path):
    provider = _RecordingProvider(fail_models={SMALL})
    _title(_manager(tmp_path), _FakeEngine(provider, small_model=SMALL))

    assert [c["model"] for c in provider.calls] == [SMALL, MAIN]   # **回落一次，明确**


def test_negative_edge_model_empty_answer_also_falls_back(tmp_path):
    provider = _RecordingProvider(empty_models={SMALL})
    _title(_manager(tmp_path), _FakeEngine(provider, small_model=SMALL))

    assert [c["model"] for c in provider.calls] == [SMALL, MAIN]


def test_negative_both_down_keeps_todays_behaviour(tmp_path):
    """两条都挂 ⇒ **仍是今天那条行为**（标题这条路整体吞掉失败，不抛、不污染回合）。"""

    provider = _RecordingProvider(fail_models={SMALL, MAIN})
    _title(_manager(tmp_path), _FakeEngine(provider, small_model=SMALL))
    assert [c["model"] for c in provider.calls] == [SMALL, MAIN]    # 没抛出去


# ── ⑥ 主链不受影响 ────────────────────────────────────────────────────────


def test_main_chain_and_tool_pool_are_untouched(tmp_path):
    ws = tmp_path / "ws2"
    (ws / ".coworker").mkdir(parents=True)
    (ws / ".coworker" / "config.toml").write_text(
        f'small_model = "{SMALL}"\n', encoding="utf-8")
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "state2")
    engine = manager.get_engine("s-w168-pool", agent="cowork", workspace=str(ws))

    assert engine.small_model == SMALL                       # 配了就在引擎上
    assert engine.model != SMALL                             # **主链模型没被换**
    assert len(engine.registry.schemas()) == 97              # **94 ＋ 取回那件 ＋ find_symbol ＋ office_document，一件不丢**
