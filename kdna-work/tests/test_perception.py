"""P4.3 perception tools — measure / ground / describe / judge."""

from __future__ import annotations

import struct
import zlib

import pytest

from coworker.perception import _detect_gate, _probe_image, perception_tools
from coworker.providers import AssistantTurn, ProviderClient


def _png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        c = struct.pack(">I", len(payload)) + tag + payload
        c += struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        return c

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit truecolor
    row = b"\x00" + bytes(rgb) * width
    idat = zlib.compress(row * height)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", idat)
        + chunk(b"IEND", b"")
    )


def _jpeg() -> bytes:
    # Minimal 2x3 SOF0-only JPEG header is enough for the dimension probe.
    hdr = bytearray(b"\xff\xd8")
    sof = bytearray(b"\xff\xc0")
    sof += struct.pack(">H", 11) + b"\x08"  # length + precision
    sof += struct.pack(">H", 3) + struct.pack(">H", 2)  # height, width
    sof += b"\x01\x11\x00\x22\x01\x33\x01"  # 1 component + tables
    return bytes(hdr + sof + b"\xff\xd9")


CODE2PPT_GATE = {
    "status": "failed",
    "logic": "l1-overlap-contrast-1",
    "background": "#FFFFFF",
    "text": [
        {
            "elementId": "e2",
            "text": "North America revenue climbs 22%",
            "fontSize": 18.0,
            "fill": "#1A1A1A",
            "x": 110.6,
            "y": 248.0,
            "bbox": {"x": 110.6, "y": 230.0, "w": 345.6, "h": 18.0},
        },
        {
            "elementId": "e4",
            "text": "Footnotes in a muted tone",
            "fontSize": 18.0,
            "fill": "#CCCCCC",
            "x": 110.6,
            "y": 568.0,
            "bbox": {"x": 110.6, "y": 550.0, "w": 270.0, "h": 18.0},
        },
    ],
    "shapes": [],
    "overlaps": [
        {
            "a": "e2",
            "b": "e3",
            "aText": "North America revenue climbs 22%",
            "bText": "North America revenue climbs 22%",
            "aBbox": {"x": 110.6, "y": 230.0, "w": 345.6, "h": 18.0},
            "bBbox": {"x": 153.3, "y": 238.0, "w": 345.6, "h": 18.0},
            "overlapPx": 3029.33,
            "fraction": 0.487,
        }
    ],
    "contrast": [
        {
            "elementId": "e4",
            "text": "Footnotes in a muted tone",
            "fill": "#CCCCCC",
            "background": "#FFFFFF",
            "ratio": 1.61,
            "threshold": 4.5,
        }
    ],
    "reason": "overlap: 'e2' vs 'e3' overlap 3029.33px²; contrast: 'e4' ratio=1.61 < 4.5.",
}

CODE2MP4_GATE = {
    "status": "failed",
    "black": {
        "filter": "blackdetect=d=0.1:pix_th=0.1",
        "minDurationSec": 0.1,
        "pixThreshold": 0.1,
        "intervals": [{"startSec": 4.8, "endSec": 14.5, "durationSec": 9.7}],
    },
    "density": {
        "minUniqueFrames": 2,
        "scenes": [
            {
                "sceneNumber": 1,
                "sceneId": "opening-contract",
                "uniqueFrameHashes": 3,
                "sampleCount": 3,
                "belowThreshold": False,
            },
            {
                "sceneNumber": 7,
                "sceneId": "composite-contract",
                "uniqueFrameHashes": 1,
                "sampleCount": 3,
                "belowThreshold": True,
            },
        ],
        "failingScenes": [
            {
                "sceneNumber": 7,
                "sceneId": "composite-contract",
                "uniqueFrameHashes": 1,
                "sampleCount": 3,
                "belowThreshold": True,
            }
        ],
    },
    "reason": "Black-frame continuity failed: 1 interval(s) ≥ 0.1s detected.",
}


class FakeProvider(ProviderClient):
    def __init__(self, caption: str = "a red square") -> None:
        self.caption = caption
        self.complete_calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.complete_calls += 1
        return AssistantTurn(text=self.caption, finish_reason="stop")

    def capabilities(self, model):
        from coworker.providers import ModelCapabilities

        return ModelCapabilities(vision=False, pdf=False)


@pytest.fixture
def tools(tmp_path):
    return perception_tools(
        provider=FakeProvider(), vision_model="ollama:qwen3.5:4b", workspace=tmp_path
    )


def _by_name(tools, name):
    return next(t for t in tools if t.__name__ == name)


# -- image probe ---------------------------------------------------------------


def test_probe_png_dimensions_and_dominant_color():
    probe = _probe_image(_png(4, 4, (255, 0, 0)))
    assert probe["format"] == "png"
    assert probe["width"] == 4
    assert probe["height"] == 4
    assert probe["dominantColor"] == "#F01010"  # 32-level quantized midpoint


def test_probe_jpeg_dimensions():
    probe = _probe_image(_jpeg())
    assert probe["format"] == "jpeg"
    assert (probe["width"], probe["height"]) == (2, 3)


def test_probe_gif_dimensions():
    data = b"GIF89a" + struct.pack("<HH", 5, 7) + b"\x00" * 20
    probe = _probe_image(data)
    assert probe["format"] == "gif"
    assert (probe["width"], probe["height"]) == (5, 7)


def test_probe_unknown_returns_none_format():
    assert _probe_image(b"not an image")["format"] is None


# -- gate detection ------------------------------------------------------------


def test_detect_report_envelope():
    g = _detect_gate(
        {
            "schemaVersion": "0.1.0",
            "producer": "video-gate",
            "logic": "l1-black-density-1",
            "status": "failed",
            "payload": {"black": {}, "density": {}},
        }
    )
    assert g is not None and g["producer"] == "video-gate" and g["kind"] == "report"


def test_detect_slide_raw_gate():
    g = _detect_gate(CODE2PPT_GATE)
    assert g is not None and g["producer"] == "slide-gate" and g["kind"] == "gate"


def test_detect_video_raw_gate():
    g = _detect_gate(CODE2MP4_GATE)
    assert g is not None and g["producer"] == "video-gate" and g["kind"] == "gate"


def test_detect_non_gate_returns_none():
    assert _detect_gate({"hello": "world"}) is None


# -- measure (A4) --------------------------------------------------------------


def test_measure_prefers_satellite_gate_json(tools, tmp_path):
    import json

    p = tmp_path / "gate.json"
    p.write_text(json.dumps(CODE2PPT_GATE))
    out = _by_name(tools, "measure")(str(p))
    assert out["source"] == "satellite"
    assert out["producer"] == "slide-gate"
    assert out["gate"]["overlaps"][0]["overlapPx"] == 3029.33


def test_measure_local_image_path(tools, tmp_path):
    p = tmp_path / "slide.png"
    p.write_bytes(_png(8, 6, (0, 128, 0)))
    out = _by_name(tools, "measure")(str(p))
    assert out["source"] == "local"
    assert out["format"] == "png"
    assert (out["width"], out["height"]) == (8, 6)
    assert "dominantColor" in out


def test_measure_missing_target(tools):
    out = _by_name(tools, "measure")("does-not-exist.png")
    assert out["source"] == "none"


# -- ground --------------------------------------------------------------------


def test_ground_structured_code2ppt_text(tools, tmp_path):
    import json

    p = tmp_path / "gate.json"
    p.write_text(json.dumps(CODE2PPT_GATE))
    out = _by_name(tools, "ground")("north america revenue", str(p))
    assert out["source"] == "structured"
    assert len(out["matches"]) == 1
    m = out["matches"][0]
    assert m["elementId"] == "e2"
    assert m["bbox"]["w"] == 345.6


def test_ground_no_match(tools, tmp_path):
    import json

    p = tmp_path / "gate.json"
    p.write_text(json.dumps(CODE2PPT_GATE))
    out = _by_name(tools, "ground")("zzz missing text", str(p))
    assert out["source"] == "structured"
    assert out["matches"] == []


# -- describe ------------------------------------------------------------------


def test_describe_satellite_gate_matches_schema_shape(tools, tmp_path):
    import json

    p = tmp_path / "gate.json"
    p.write_text(json.dumps(CODE2PPT_GATE))
    report = _by_name(tools, "describe")(str(p))
    assert report["schemaVersion"] == "0.1.0"
    assert report["producer"] == "slide-gate"
    assert report["logic"] == "l1-overlap-contrast-1"
    assert report["status"] == "failed"
    assert report["payload"]["overlaps"][0]["a"] == "e2"
    assert report["payload"]["contrast"][0]["threshold"] == 4.5


def test_describe_image_produces_kdnawork_observation(tools, tmp_path):
    p = tmp_path / "slide.png"
    p.write_bytes(_png(4, 4, (255, 0, 0)))
    report = _by_name(tools, "describe")(str(p))
    assert report["producer"] == "kdnawork"
    assert report["logic"] == "l1-image-observation-1"
    assert report["status"] == "observed"
    assert report["payload"]["captions"][0]["captionText"] == "a red square"
    assert report["payload"]["captions"][0]["visionModel"] == "ollama:qwen3.5:4b"


# -- judge ---------------------------------------------------------------------


def test_judge_cites_element_coordinate_measured(tools, tmp_path):
    import json

    p = tmp_path / "gate.json"
    p.write_text(json.dumps(CODE2PPT_GATE))
    out = _by_name(tools, "judge")(str(p))
    assert out["verdict"] == "failed"
    dims = {f["dimension"] for f in out["findings"]}
    assert dims == {"overlap", "contrast"}
    ov = next(f for f in out["findings"] if f["dimension"] == "overlap")
    assert ov["ref"] == "e2 vs e3"
    assert ov["measured"]["overlapPx"] == 3029.33
    assert ov["coordinates"]["a"]["h"] == 18.0
    ct = next(f for f in out["findings"] if f["dimension"] == "contrast")
    assert ct["ref"] == "e4"
    assert ct["measured"]["ratio"] == 1.61
    assert ct["threshold"]["contrastMinRatio"] == 4.5


def test_judge_code2mp4_failing_scene(tools, tmp_path):
    import json

    p = tmp_path / "gate.json"
    p.write_text(json.dumps(CODE2MP4_GATE))
    out = _by_name(tools, "judge")(str(p))
    assert out["verdict"] == "failed"
    dims = {f["dimension"] for f in out["findings"]}
    assert dims == {"black-frame", "scene-density"}


# -- D5.1 zero-satellite full function + registration --------------------------


def test_zero_satellite_engine_registers_and_runs_perception_tools(tmp_path):
    from coworker.agent import build_code_engine
    from coworker.engine import ApprovalOutcome

    async def approve(req):
        return ApprovalOutcome.APPROVED

    # No satellites.json / app-manifest in tmp_path → zero satellites.
    (tmp_path / "slide.png").write_bytes(_png(4, 4, (255, 0, 0)))
    engine = build_code_engine(
        workspace=str(tmp_path),
        model="deepseek:deepseek-v4-pro",
        provider=FakeProvider(),
        approver=approve,
    )
    names = engine.registry.names()
    for t in ("measure", "ground", "describe", "judge"):
        assert t in names, f"perception tool {t} not registered"
    out = engine.registry.execute("measure", {"target": "slide.png"})
    assert out["source"] == "local"
    assert out["format"] == "png"
