"""Explicit visual observations use the live engine, never a new provider or local fiction."""
import base64
import json
import struct
import zlib

import pytest

from coworker import perception, usage
from coworker.agent import build_engine
from coworker.agents import cowork_agent
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.roots import RootDir
from test_perception import CODE2PPT_GATE, _png


class Capture(ProviderClient):
    def __init__(self, *, vision=True, answer="A = 12; B = 31", fail=False):
        self.vision, self.answer, self.fail = vision, answer, fail
        self.calls = []
        self.during_call = lambda: None

    def capabilities(self, model):
        if self.vision == "error":
            raise RuntimeError("capability unavailable")
        return ModelCapabilities(vision=self.vision, pdf=False)

    def complete(self, **kwargs):
        self.calls.append((kwargs, usage.current_scope()))
        self.during_call()
        if self.fail:
            raise RuntimeError("private provider failure must not escape")
        return AssistantTurn(text=self.answer, finish_reason="stop")


@pytest.fixture
def live(tmp_path):
    path = tmp_path / "chart.png"
    path.write_bytes(_png(2, 3, (100, 120, 140)))
    provider = Capture()
    engine = build_engine(agent=cowork_agent(), workspace=tmp_path, provider=provider,
                          model="deepseek:deepseek-flash", vision_model="", session_id="visual-session")
    return engine, provider, path


def call(engine, name, target="chart.png", **kwargs):
    return engine.registry.execute(name, {"target": target, **kwargs})


def test_live_main_model_observes_bytes_and_attribution_without_changing_local_measure(live):
    engine, provider, path = live
    local = call(engine, "measure")
    assert local["source"] == "local" and local["width"] == 2 and local["height"] == 3
    assert provider.calls == []
    result = call(engine, "describe")
    payload = result["payload"]
    assert result["status"] == "observed" and payload["semantic_source"] == "model"
    assert payload["selected_model"] == engine.model
    assert payload["captions"][0]["captionText"] == provider.answer
    request, scope = provider.calls[0]
    assert request["model"] == engine.model and scope.session_id == "visual-session"
    sent = request["messages"][0]["content"][1]["image_url"]["url"]
    assert base64.b64decode(sent.split(",", 1)[1]) == path.read_bytes()
    assert call(engine, "measure") == local and len(provider.calls) == 1
    observed = call(engine, "measure", use_vision=True)
    assert observed["source"] == "local+model" and observed["caption"] == provider.answer


def test_live_model_provider_and_explicit_choice_are_not_cached(live):
    engine, original, _ = live
    call(engine, "describe")
    replacement = Capture(answer="new provider observation")
    engine.provider = replacement
    engine.model = "other:visual"
    assert call(engine, "describe")["payload"]["captions"][0]["captionText"] == replacement.answer
    assert replacement.calls[0][0]["model"] == "other:visual" and len(original.calls) == 1
    engine.vision_model = "explicit:vision"
    replacement.vision = False  # Explicit configuration wins; no silent model substitution.
    call(engine, "ground", query="A")
    assert replacement.calls[-1][0]["model"] == "explicit:vision"
    replacement.fail = True
    failed = call(engine, "describe")
    assert failed["status"] == "failed" and failed["selected_model"] == "explicit:vision"
    assert "private provider" not in json.dumps(failed)
    assert all(c[0]["model"] == "explicit:vision" for c in replacement.calls[1:])


def test_data_url_observation_preserves_owned_provider_guards(live):
    from coworker.assistant_runtime import GuardedProvider
    engine, provider, path = live
    guards = []
    engine.provider = GuardedProvider(provider, lambda: guards.append("before"), lambda: guards.append("after"))
    target = "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()
    result = call(engine, "describe", target)
    assert result["status"] == "observed" and guards == ["before", "after"]
    assert provider.calls[0][0]["model"] == engine.model


@pytest.mark.parametrize("vision", [False, "error"])
def test_missing_visual_capability_is_unavailable_with_no_model_call(live, vision):
    engine, provider, _ = live
    provider.vision = vision
    result = call(engine, "describe")
    assert result["status"] == "unavailable" and result["error"] == "vision-model-unavailable"
    measured = call(engine, "measure", use_vision=True)
    assert measured["source"] == "local" and measured["semantic_status"] == "unavailable"
    assert provider.calls == []


def test_empty_caption_is_failed_not_observed(live):
    engine, provider, _ = live
    provider.answer = " \n"
    result = call(engine, "describe")
    assert result["status"] == "failed" and result["error"] == "vision-observation-failed"
    assert "captions" not in result


def test_current_readonly_roots_and_revocation_guard(live, tmp_path):
    engine, provider, path = live
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    other = outside / "other.png"
    other.write_bytes(path.read_bytes())
    (tmp_path / "escape.png").symlink_to(other)
    for target in (str(other), "escape.png", f"../{outside.name}/other.png"):
        assert call(engine, "describe", target)["error"].startswith("target-outside-readable-roots")
    assert provider.calls == []
    engine.roots.append(RootDir(outside, writable=False))
    assert call(engine, "describe", str(other))["status"] == "observed"
    engine.roots.pop()
    assert call(engine, "describe", str(other))["semantic_status"] == "unavailable"
    engine.roots[:] = [RootDir(outside, writable=False)]
    assert call(engine, "describe", "other.png")["status"] == "observed"


def test_source_revoked_during_validation_never_calls_provider(live, monkeypatch):
    engine, provider, _ = live
    original = perception._validated_image
    def revoke(*args):
        result = original(*args)
        engine.roots.clear()
        return result
    monkeypatch.setattr(perception, "_validated_image", revoke)
    assert call(engine, "describe")["error"].startswith("target-outside-readable-roots")
    assert provider.calls == []


@pytest.mark.parametrize("phase", ["before", "during"])
def test_stop_does_not_release_a_claim_of_observation(live, phase):
    engine, provider, _ = live
    if phase == "before":
        engine.request_interrupt()
    else:
        provider.during_call = engine.request_interrupt
    result = call(engine, "describe")
    assert result["error"] == "perception-cancelled" and "captions" not in result
    assert len(provider.calls) == (0 if phase == "before" else 1)


def test_runtime_guard_is_used_before_and_after_same_provider(live):
    engine, provider, _ = live
    live_identity = [True]
    def guard():
        if not live_identity[0]:
            raise RuntimeError("identity expired")
    engine.runtime_guard = guard
    provider.during_call = lambda: live_identity.__setitem__(0, False)
    with pytest.raises(RuntimeError, match="identity expired"):
        call(engine, "describe")
    with pytest.raises(RuntimeError, match="identity expired"):
        call(engine, "describe")
    assert len(provider.calls) == 1


@pytest.mark.parametrize("mutation", ["truncated", "crc", "json", "mime", "base64", "oversize"])
def test_invalid_images_never_leave_session(live, monkeypatch, mutation):
    engine, provider, path = live
    data = path.read_bytes()
    target = "chart.png"
    if mutation == "truncated":
        path.write_bytes(data[:-2])
    elif mutation == "crc":
        path.write_bytes(data[:20] + bytes([data[20] ^ 1]) + data[21:])
    elif mutation == "json":
        path.write_text('{"private": "not an image"}')
    elif mutation == "mime":
        target = "data:image/jpeg;base64," + base64.b64encode(data).decode()
    elif mutation == "base64":
        target = "data:image/png;base64,%%%"
    elif mutation == "oversize":
        monkeypatch.setattr("coworker.attachments.MAX_IMAGE_CHARS", 10)
    result = call(engine, "describe", target)
    assert result["semantic_status"] == "unavailable" and "error" in result
    assert provider.calls == []


def test_structured_gate_is_never_uploaded_as_image(live):
    engine, provider, path = live
    path.write_text(json.dumps(CODE2PPT_GATE))
    assert call(engine, "measure", use_vision=True)["source"] == "satellite"
    assert call(engine, "describe")["producer"] == "slide-gate"
    assert call(engine, "ground", query="north america")["source"] == "structured"
    result = call(engine, "judge", use_auxiliary=True)
    assert result["verdict"] == "failed" and result["aesthetic"] is None
    assert provider.calls == []


@pytest.mark.parametrize("width,raw", [(100_000_000, b"\x00"), (2, b"\x00"), (2, b"\x05" + bytes(6))])
def test_png_layout_is_bounded_before_allocation_or_model_call(live, monkeypatch, width, raw):
    engine, provider, path = live
    def chunk(tag, payload):
        return (struct.pack(">I", len(payload)) + tag + payload
                + struct.pack(">I", zlib.crc32(tag + payload) & 0xffffffff))
    image = (perception._PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, 1, 8, 2, 0, 0, 0))
             + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    path.write_bytes(image)
    allocations = []
    def bounded_array(value=b""):
        if isinstance(value, int):
            allocations.append(value)
            assert value <= perception._MAX_DECODED_IMAGE
        return bytearray(value)
    monkeypatch.setattr(perception, "bytearray", bounded_array, raising=False)
    call(engine, "measure")  # Local probe has the same pre-allocation limit.
    assert all(n <= perception._MAX_DECODED_IMAGE for n in allocations)
    result = call(engine, "describe")
    assert result["error"] == "invalid-image-data" and provider.calls == []
