"""Perception tools (P4.3): measure / ground / describe / judge.

Explicit observations use the configured vision model, or the live main model
when it supports images. This does not change passive attachment captioning.

  - ``measure``  — satellite gate output first (A4); local basic measurement for
    ad-hoc images (stdlib-only probe; the packaged sidecar excludes PIL).
  - ``ground``   — text -> coordinates. Structured gate data (fielded text +
    bbox) first, vision_model grounding fallback.
  - ``describe`` — emit a ``perception-report@0.1.0`` envelope (the P4.2 schema
    at docs/integration/perception-report.schema.json).
  - ``judge``    — grounded aesthetic judgment: cite element/coordinate/measured
    value; no prose. A gate JSON is never submitted as an image or replaced by
    a model rating.
  - ``compose_criticism`` — W-7 T3-A: assemble a structured criticism (中性
    schema §12) from user feedback + rubric asset text + perception report. The
    main model does the semantic mapping; this tool only loads context + runs
    the deterministic conflict detection (relation 新增/修改/推翻).

All four read satellite gate artifacts as plain files; none requires a live
satellite process, so zero-satellite environments stay fully functional (D5.1).
"""

from __future__ import annotations

import base64
import json
import struct
import zlib
from contextlib import nullcontext
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Optional

from coworker.tools.schema import ToolMetadata, tool

_PNG_SIG = b"\x89PNG\r\n\x1a\n"

# Documented visual-gate defaults — used only to
# annotate a finding's threshold where the gate output omits it inline.
_OVERLAP_MIN_FRACTION = 0.25
_OVERLAP_MIN_AREA_PX = 1.0

_COUNTER_LIMIT = 1 << 20  # compressed PNG inspection bound
_MAX_DECODED_IMAGE = 64 * 1024 * 1024


class _PerceptionRefused(ValueError):
    pass


# --------------------------------------------------------------------------- #
# stdlib-only image probe (no PIL — bundle size / signing surface)
# --------------------------------------------------------------------------- #

def _probe_image(data: bytes) -> dict[str, Any]:
    fmt = width = height = None
    dominant = None
    if data[:8] == _PNG_SIG and len(data) >= 26:
        fmt = "png"
        width, height = struct.unpack(">II", data[16:24])
        bit_depth, color_type = data[24], data[25]
        if bit_depth == 8 and color_type in (2, 6):
            dominant = _png_dominant_color(data)
    elif data[:2] == b"\xff\xd8":
        fmt = "jpeg"
        dims = _jpeg_dimensions(data)
        if dims:
            width, height = dims
    elif data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        fmt = "gif"
        width, height = struct.unpack("<HH", data[6:10])
    elif data[:2] == b"BM" and len(data) >= 26:
        fmt = "bmp"
        width, height = struct.unpack("<ii", data[18:26])

    out: dict[str, Any] = {"format": fmt, "width": width, "height": height}
    if dominant is not None:
        out["dominantColor"] = dominant
    return out


def _jpeg_dimensions(data: bytes) -> Optional[tuple[int, int]]:
    i, n = 2, len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height = struct.unpack(">H", data[i + 5 : i + 7])[0]
            width = struct.unpack(">H", data[i + 7 : i + 9])[0]
            return width, height
        seglen = struct.unpack(">H", data[i + 2 : i + 4])[0]
        i += 2 + seglen
    return None


def _png_scanlines(header: bytes) -> list[tuple[int, int]]:
    """Return (rows, row_bytes) for PNG passes, checking the allocation bound first."""
    if len(header) != 13:
        raise ValueError("invalid PNG header")
    width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", header)
    depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
    if (not width or not height or depth not in depths.get(color, ())
            or compression != 0 or filtering != 0 or interlace not in (0, 1)):
        raise ValueError("invalid PNG layout")
    bits = depth * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    passes = ((0, 0, 1, 1),) if not interlace else (
        (0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
        (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
    rows = []
    for left, top, step_x, step_y in passes:
        w = max(0, (width - left + step_x - 1) // step_x)
        h = max(0, (height - top + step_y - 1) // step_y)
        if w and h:
            rows.append((h, (w * bits + 7) // 8))
    if sum(h * (stride + 1) for h, stride in rows) > _MAX_DECODED_IMAGE:
        raise ValueError("PNG decoded image exceeds observation limit")
    return rows


def _png_dominant_color(data: bytes) -> Optional[str]:
    """Downsample-decode an 8-bit RGB/RGBA PNG and return the most frequent
    quantized color. Pure stdlib (zlib); returns None on any malformed input."""
    try:
        width, height = struct.unpack(">II", data[16:24])
        color_type = data[25]
        channels = 4 if color_type == 6 else 3
        bpp = channels
        passes = _png_scanlines(data[16:29])
        if data[28] != 0:  # This local color probe does not reconstruct Adam7 passes.
            return None
        expected = sum(h * (stride + 1) for h, stride in passes)

        idat = bytearray()
        pos = 8
        n = len(data)
        while pos + 8 <= n:
            length = struct.unpack(">I", data[pos : pos + 4])[0]
            ctype = data[pos + 4 : pos + 8]
            if ctype == b"IDAT":
                idat += data[pos + 8 : pos + 8 + length]
            pos += 12 + length
        if len(idat) > _COUNTER_LIMIT:
            return None
        decoder = zlib.decompressobj()
        raw = decoder.decompress(bytes(idat), _MAX_DECODED_IMAGE + 1)
        if len(raw) != expected or not decoder.eof:
            return None

        stride = width * channels
        rows: list[bytearray] = []
        prev = bytearray(stride)
        idx = 0
        for _ in range(height):
            ft = raw[idx]
            if ft > 4:
                return None
            idx += 1
            line = bytearray(raw[idx : idx + stride])
            idx += stride
            if ft == 1:  # Sub
                for x in range(bpp, stride):
                    line[x] = (line[x] + line[x - bpp]) & 0xFF
            elif ft == 2:  # Up
                for x in range(stride):
                    line[x] = (line[x] + prev[x]) & 0xFF
            elif ft == 3:  # Average
                for x in range(stride):
                    a = line[x - bpp] if x >= bpp else 0
                    line[x] = (line[x] + ((a + prev[x]) >> 1)) & 0xFF
            elif ft == 4:  # Paeth
                for x in range(stride):
                    a = line[x - bpp] if x >= bpp else 0
                    b = prev[x]
                    c = prev[x - bpp] if x >= bpp else 0
                    p = a + b - c
                    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                    pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                    line[x] = (line[x] + pr) & 0xFF
            rows.append(line)
            prev = line

        from collections import Counter

        counts: Counter = Counter()
        step_w = max(1, width // 64)
        step_h = max(1, height // 64)
        for y in range(0, height, step_h):
            row = rows[y]
            for x in range(0, width, step_w):
                o = x * channels
                counts[(row[o] // 32, row[o + 1] // 32, row[o + 2] // 32)] += 1
        if not counts:
            return None
        (rq, gq, bq), _ = counts.most_common(1)[0]
        return "#{:02X}{:02X}{:02X}".format(
            min(rq * 32 + 16, 255), min(gq * 32 + 16, 255), min(bq * 32 + 16, 255)
        )
    except Exception:
        return None


def _to_data_url(data: bytes) -> str:
    mime = "image/png"
    if data[:8] == _PNG_SIG:
        mime = "image/png"
    elif data[:2] == b"\xff\xd8":
        mime = "image/jpeg"
    elif data[:6] in (b"GIF87a", b"GIF89a"):
        mime = "image/gif"
    elif data[:2] == b"BM":
        mime = "image/bmp"
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


# --------------------------------------------------------------------------- #
# target loading + satellite gate detection
# --------------------------------------------------------------------------- #

def _readable_path(target: str, workspace: Optional[Path], roots: Optional[list[Path]]) -> Path:
    allowed = [Path(r).resolve() for r in (roots if roots is not None else ([workspace] if workspace else []))]
    path = Path(target).expanduser()
    if not path.is_absolute() and allowed:
        path = allowed[0] / path
    path = path.resolve()
    if not any(path.is_relative_to(root) for root in allowed):
        raise _PerceptionRefused("target-outside-readable-roots: use request_directory for another folder")
    return path


def _load_target(target: str, workspace: Optional[Path], roots: Optional[list[Path]] = None) -> tuple[str, Any]:
    """Load only within the session's current readable roots; data URLs contain their own bytes."""
    from .attachments import MAX_IMAGE_CHARS
    if not target:
        return "missing", None
    if target.startswith("data:"):
        if len(target) > MAX_IMAGE_CHARS:
            raise _PerceptionRefused("image-too-large")
        return "data_url", target
    p = _readable_path(target, workspace, roots)
    if p.is_file():
        try:
            # Bound before and during reading; this is an observation input, not a file-transfer API.
            with p.open("rb") as handle:
                data = handle.read(MAX_IMAGE_CHARS + 1)
            if len(data) > MAX_IMAGE_CHARS:
                raise _PerceptionRefused("image-too-large")
            return "path", data
        except OSError:
            return "missing", None
    return "missing", None


def _as_json(data: bytes) -> Optional[dict]:
    try:
        doc = json.loads(data.decode("utf-8"))
    except Exception:
        return None
    return doc if isinstance(doc, dict) else None


def _detect_gate(doc: dict) -> Optional[dict[str, Any]]:
    """Classify a JSON doc as a visual gate artifact. Returns
    {"producer", "kind", ...} or None. kind in {"report", "gate"}."""
    if doc.get("schemaVersion") == "0.1.0" and doc.get("producer") in (
        "video-gate",
        "slide-gate",
        "kdna-work",
        "kdnawork",
    ):
        return {"producer": doc["producer"], "kind": "report", "report": doc}
    if {"black", "density", "status"} <= set(doc):
        return {"producer": "video-gate", "kind": "gate", "gate": doc}
    if {"overlaps", "contrast", "background", "status"} <= set(doc):
        return {"producer": "slide-gate", "kind": "gate", "gate": doc}
    return None


def _gate_payload(gate: dict[str, Any]) -> dict[str, Any]:
    """Return the raw gate result regardless of envelope vs raw shape."""
    if gate["kind"] == "report":
        return gate["report"].get("payload") or {}
    return gate["gate"]


def _gate_logic(gate: dict[str, Any]) -> str:
    if gate["kind"] == "report":
        return gate["report"].get("logic") or ""
    g = gate["gate"]
    if gate["producer"] == "video-gate":
        return "l1-black-density-1"
    return g.get("logic") or "l1-overlap-contrast-1"


def _image_bytes(kind: str, data: Any) -> Optional[bytes]:
    if kind == "path" and isinstance(data, bytes):
        return data
    if kind == "data_url" and isinstance(data, str):
        try:
            _, b64 = data.split(",", 1)
            return base64.b64decode(b64)
        except Exception:
            return None
    return None


def _vision_text(
    provider: Any, vision_model: str, prompt: str, data_url: str
) -> Optional[str]:
    if not vision_model or not data_url:
        return None
    try:
        turn = provider.complete(
            model=vision_model,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
        )
        return (turn.text or "").strip() or None
    except Exception:
        return None


def _caption_sync(provider: Any, vision_model: str, data_url: str) -> Optional[str]:
    """Explicit observations are fresh and stay on this provider; no global caption cache."""
    from .vision_caption import CAPTION_PROMPT, MAX_CAPTION_CHARS
    text = _vision_text(provider, vision_model, CAPTION_PROMPT, data_url)
    return text[:MAX_CAPTION_CHARS] if text else None


def _validated_image(kind: str, data: Any) -> tuple[bytes, str]:
    from .attachments import MAX_IMAGE_CHARS
    expected_mime = ""
    if kind == "data_url":
        try:
            header, encoded = data.split(",", 1)
            if not header.startswith("data:image/") or not header.endswith(";base64"):
                raise ValueError()
            expected_mime = header[5:-7].lower()
            image = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            raise _PerceptionRefused("invalid-image-data") from None
    elif kind == "path" and isinstance(data, bytes):
        image = data
    else:
        raise _PerceptionRefused("invalid-image-data")
    if 4 * ((len(image) + 2) // 3) + 32 > MAX_IMAGE_CHARS:
        raise _PerceptionRefused("image-too-large")
    if image.startswith(_PNG_SIG):
        # Browser screenshots are PNG: reject truncated chunks, CRC damage and
        # broken streams before sending them. Bound decompression without a new codec dependency.
        pos, chunks, compressed, header = 8, [], bytearray(), b""
        try:
            while pos < len(image):
                length = struct.unpack(">I", image[pos:pos + 4])[0]
                tag = image[pos + 4:pos + 8]
                end = pos + 12 + length
                if end > len(image): raise ValueError()
                payload = image[pos + 8:pos + 8 + length]
                crc = struct.unpack(">I", image[pos + 8 + length:end])[0]
                if zlib.crc32(tag + payload) & 0xffffffff != crc: raise ValueError()
                chunks.append(tag)
                if tag == b"IHDR": header = payload
                if tag == b"IEND" and payload: raise ValueError()
                if tag == b"IDAT": compressed.extend(payload)
                pos = end
            if (not chunks or chunks[0] != b"IHDR" or chunks[-1] != b"IEND"
                    or chunks.count(b"IHDR") != 1 or chunks.count(b"IEND") != 1 or not compressed):
                raise ValueError()
            passes = _png_scanlines(header)
            expected = sum(h * (stride + 1) for h, stride in passes)
            decoder = zlib.decompressobj()
            decoded = decoder.decompress(bytes(compressed), expected + 1)
            if len(decoded) != expected or not decoder.eof or decoder.unused_data:
                raise ValueError()
            offset = 0
            for rows, stride in passes:
                for _ in range(rows):
                    if decoded[offset] > 4:
                        raise ValueError()
                    offset += stride + 1
        except (ValueError, struct.error, zlib.error):
            raise _PerceptionRefused("invalid-image-data") from None
    elif image.startswith(b"\xff\xd8"):
        if not image.endswith(b"\xff\xd9") or b"\xff\xda" not in image:
            raise _PerceptionRefused("invalid-image-data")
    elif image.startswith((b"GIF87a", b"GIF89a")):
        if len(image) < 14 or not image.endswith(b";"):
            raise _PerceptionRefused("invalid-image-data")
    elif image.startswith(b"BM"):
        if len(image) < 54 or int.from_bytes(image[2:6], "little") != len(image):
            raise _PerceptionRefused("invalid-image-data")
    else:
        raise _PerceptionRefused("unsupported-image-format")
    probe = _probe_image(image)
    if not probe["width"] or not probe["height"] or probe["width"] <= 0 or probe["height"] <= 0:
        raise _PerceptionRefused("invalid-image-data")
    url = _to_data_url(image)
    if expected_mime and expected_mime != url[5:url.index(";")]:
        raise _PerceptionRefused("image-mime-mismatch")
    return image, url


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _wrap_report(
    *, producer: str, logic: str, status: str, payload: dict, reason: Any, subject: dict
) -> dict[str, Any]:
    return {
        "schemaVersion": "0.1.0",
        "producer": producer,
        "logic": logic,
        "status": status,
        "generatedAt": _now(),
        "subject": subject,
        "reason": reason,
        "aesthetic": None,
        "payload": payload,
    }


def _describe_report(gate: dict[str, Any], ref: str) -> dict[str, Any]:
    """Build a perception-report@0.1.0 envelope from a visual gate artifact."""
    producer = gate["producer"]
    payload = _gate_payload(gate)
    if producer == "video-gate":
        return _wrap_report(
            producer=producer,
            logic=_gate_logic(gate),
            status=payload.get("status", "observed"),
            payload={"black": payload.get("black", {}), "density": payload.get("density", {})},
            reason=payload.get("reason"),
            subject={"kind": "video", "ref": ref},
        )
    return _wrap_report(
        producer=producer,
        logic=_gate_logic(gate),
        status=payload.get("status", "observed"),
        payload={
            "background": payload.get("background", ""),
            "text": payload.get("text", []),
            "shapes": payload.get("shapes", []),
            "overlaps": payload.get("overlaps", []),
            "contrast": payload.get("contrast", []),
        },
        reason=payload.get("reason"),
        subject={"kind": "slide", "ref": ref},
    )


def _slide_gate_text_items(gate: dict[str, Any]) -> list[dict[str, Any]]:
    payload = _gate_payload(gate)
    return payload.get("text") or []


def _findings(gate: dict[str, Any]) -> list[dict[str, Any]]:
    """Grounded findings from a visual gate: element/coordinate/measured/threshold."""
    payload = _gate_payload(gate)
    findings: list[dict[str, Any]] = []
    if gate["producer"] == "video-gate":
        black = payload.get("black") or {}
        for it in black.get("intervals") or []:
            findings.append(
                {
                    "dimension": "black-frame",
                    "ref": f"{it.get('startSec')}–{it.get('endSec')}s",
                    "measured": {"durationSec": it.get("durationSec")},
                    "threshold": {"minDurationSec": black.get("minDurationSec")},
                    "coordinates": {"startSec": it.get("startSec"), "endSec": it.get("endSec")},
                }
            )
        density = payload.get("density") or {}
        for scene in density.get("failingScenes") or []:
            findings.append(
                {
                    "dimension": "scene-density",
                    "ref": scene.get("sceneId") or f"scene {scene.get('sceneNumber')}",
                    "measured": {"uniqueFrameHashes": scene.get("uniqueFrameHashes")},
                    "threshold": {"minUniqueFrames": density.get("minUniqueFrames")},
                    "coordinates": None,
                }
            )
        return findings

    # slide-gate
    bbox_by_id = {t.get("elementId"): t.get("bbox") for t in payload.get("text") or []}
    for o in payload.get("overlaps") or []:
        findings.append(
            {
                "dimension": "overlap",
                "ref": f"{o.get('a')} vs {o.get('b')}",
                "measured": {"overlapPx": o.get("overlapPx"), "fraction": o.get("fraction")},
                "threshold": {
                    "overlapMinFraction": _OVERLAP_MIN_FRACTION,
                    "overlapMinAreaPx": _OVERLAP_MIN_AREA_PX,
                },
                "coordinates": {"a": o.get("aBbox"), "b": o.get("bBbox")},
            }
        )
    for c in payload.get("contrast") or []:
        findings.append(
            {
                "dimension": "contrast",
                "ref": c.get("elementId"),
                "measured": {"ratio": c.get("ratio")},
                "threshold": {"contrastMinRatio": c.get("threshold")},
                "coordinates": bbox_by_id.get(c.get("elementId")),
            }
        )
    return findings


# --------------------------------------------------------------------------- #
# tool factories
# --------------------------------------------------------------------------- #

def perception_tools(
    *, provider: Any, vision_model: str, workspace: Optional[Path],
    engine_resolver: Optional[Callable[[], Any]] = None,
) -> list[Any]:
    def current():
        engine = engine_resolver() if engine_resolver else None
        if engine is not None:
            engine.check_runtime()
            if engine._cancel.is_set():
                raise _PerceptionRefused("perception-cancelled")
        return engine

    def load(target):
        engine = current()
        roots = [Path(r.path) for r in engine.roots] if engine is not None else None
        path = _readable_path(target, workspace, roots) if target and not target.startswith("data:") else None

        def check_source():
            live = current()
            if live is not engine:
                raise _PerceptionRefused("perception-session-changed")
            live_roots = [Path(r.path) for r in live.roots] if live is not None else None
            if path is not None and _readable_path(target, workspace, live_roots) != path:
                raise _PerceptionRefused("perception-target-changed")

        result = _load_target(target, workspace, roots)
        check_source()
        return *result, check_source

    def semantic(kind, data, check_source, prompt=None):
        image, url = _validated_image(kind, data)
        check_source()
        engine = current()
        selected_provider = engine.provider if engine is not None else provider
        selected_model = (engine.vision_model if engine is not None else vision_model) or ""
        if not selected_model and engine is not None:
            try:
                if selected_provider.capabilities(engine.model).vision:
                    selected_model = engine.model
            except Exception:
                pass
        if not selected_model:
            return image, None, {"semantic_status": "unavailable", "reason": "vision-model-unavailable"}
        from . import usage
        check_source()
        scope = usage.use_scope(engine._usage_scope()) if engine is not None else nullcontext()
        with scope:
            answer = (_vision_text(selected_provider, selected_model, prompt, url) if prompt
                      else _caption_sync(selected_provider, selected_model, url))
        check_source()
        return image, answer, {"semantic_status": "observed" if answer else "failed",
                              "selected_model": selected_model, "semantic_source": "model",
                              **({} if answer else {"reason": "vision-observation-failed"})}

    def guarded(fn):
        @wraps(fn)
        def call(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except _PerceptionRefused as exc:
                return {"source": "none", "error": str(exc), "semantic_status": "unavailable"}
        return call

    @guarded
    def measure(target: str, use_vision: bool = False) -> dict[str, Any]:
        """Measure a visual artifact. Satellite-produced gate JSON is read first (its
        structured output is authoritative, not re-measured locally — A4); otherwise a
        non-satellite image is probed locally (format, pixel size, PNG dominant color),
        Only use_vision=true sends image bytes to the configured vision model, or the current main model if it supports images. Local measurement alone cannot read visible text. target is a
        workspace-relative path, an absolute path, or a data: URL.
        """
        kind, data, check_source = load(target)
        if kind == "missing":
            return {"source": "none", "error": "target not found or unreadable"}

        doc = _as_json(data) if kind == "path" else None
        gate = _detect_gate(doc) if doc is not None else None
        if gate is not None:
            if gate["kind"] == "report":
                r = gate["report"]
                return {
                    "source": "satellite",
                    "producer": r["producer"],
                    "logic": r["logic"],
                    "status": r["status"],
                    "reason": r.get("reason"),
                    "gate": r.get("payload"),
                }
            g = gate["gate"]
            return {
                "source": "satellite",
                "producer": gate["producer"],
                "logic": _gate_logic(gate),
                "status": g.get("status"),
                "reason": g.get("reason"),
                "gate": _gate_payload(gate),
            }

        img = _image_bytes(kind, data)
        if img is None:
            return {"source": "none", "error": "not a satellite gate artifact or image"}
        probe = _probe_image(img)
        if probe["format"] is None:
            return {"source": "none", "error": "unrecognized image format"}
        result: dict[str, Any] = {"source": "local", **probe}
        if use_vision:
            _, caption, observation = semantic(kind, data, check_source)
            result.update(observation)
            if caption:
                result["source"] = "local+model"
                result["caption"] = caption
        return result

    @guarded
    def ground(query: str, target: str) -> dict[str, Any]:
        """Locate text within a visual artifact and return its coordinates. Structured
        gate data (fielded text + bbox) is authoritative; a vision model is used as a
        grounding fallback only when no structured text is available. This sends actual
        image bytes to the configured visual model, or current vision-capable main model.
        query is the text
        to locate; target is a workspace-relative/absolute path or a data: URL.
        """
        kind, data, check_source = load(target)
        doc = _as_json(data) if kind == "path" else None
        gate = _detect_gate(doc) if doc is not None else None
        if gate is not None and gate["producer"] == "slide-gate":
            q = (query or "").lower()
            matches = [
                {
                    "elementId": t.get("elementId"),
                    "text": t.get("text"),
                    "x": t.get("x"),
                    "y": t.get("y"),
                    "bbox": t.get("bbox"),
                }
                for t in _slide_gate_text_items(gate)
                if q and q in (t.get("text") or "").lower()
            ]
            return {"source": "structured", "query": query, "matches": matches}

        if kind not in ("path", "data_url"):
            return {"source": "none", "query": query, "matches": [], "semantic_status": "unavailable"}
        _, answer, observation = semantic(kind, data, check_source, (
            "Locate the text that matches this query and return its position as pixel coordinates "
            "relative to the top-left corner. Reply as JSON: {\"text\": string, \"x\": number, "
            "\"y\": number, \"width\": number, \"height\": number}.\n\nQuery: " + (query or "")
        ))
        return {"source": "vision" if answer else "none", "query": query, **observation,
                **({"result": answer} if answer else {"matches": []})}

    @guarded
    def describe(target: str) -> dict[str, Any]:
        """Produce a perception report for a visual artifact, conforming to the
        perception-report@0.1.0 schema. Satellite gate JSON is wrapped into its
        producer envelope; an ad-hoc image becomes a kdnawork observation with a
        vision-model caption. target is a workspace-relative/absolute path or a data: URL.
        """
        kind, data, check_source = load(target)
        if kind == "missing":
            return {"error": "target not found or unreadable"}

        doc = _as_json(data) if kind == "path" else None
        gate = _detect_gate(doc) if doc is not None else None
        if gate is not None:
            if gate["kind"] == "report":
                return gate["report"]
            return _describe_report(gate, ref=target)

        image, caption, observation = semantic(kind, data, check_source)
        if not caption:
            return {"source": "none", "status": observation["semantic_status"], **observation,
                    "error": observation["reason"]}
        return _wrap_report(
            producer="kdnawork", logic="l1-image-observation-1", status="observed",
            payload={"captions": [{"imageHash": _sha256(image), "visionModel": observation["selected_model"],
                                   "captionText": caption}], **observation},
            reason=None, subject={"kind": "image", "ref": target},
        )

    def compose_criticism(
        dimension_ref: str = "",
        criterion_ref: str = "",
        statement: str = "",
        evidence_ref: str = "",
        user_quote: str = "",
        rubric_text: str = "",
        perception_report: Optional[dict] = None,
        existing_criteria: Optional[list] = None,
        contradicts_ref: Optional[str] = None,
    ) -> dict[str, Any]:
        """Assemble a structured criticism from user feedback (W-7 T3-A).

        You (the main model) do the semantic mapping — read the user's words
        (``user_quote``) against the rubric asset text (``rubric_text``) and the
        perception report's L1 findings (``perception_report``, from ``judge``),
        then fill ``dimension_ref`` / ``criterion_ref`` / ``statement`` /
        ``evidence_ref``. This tool only loads that context and returns the
        schema-ized Criticism — it does NOT run a second inference engine.

        The ``relation`` field (新增/修改/推翻) is computed deterministically by
        conflict detection: a ``criterion_ref`` already present in
        ``existing_criteria`` is 修改 (never silently re-added); a
        ``contradicts_ref`` pointing at an existing criterion is 推翻 (先后矛盾).

        ``existing_criteria`` is a NEUTRAL projection: ``[{"ref": "...", "statement":
        "..."}]`` — satellite payload structure stays satellite-side (T3-B adapter).
        """
        from .feedback import Criticism, detect_relation

        if not (dimension_ref and criterion_ref and statement):
            return {
                "ok": False,
                "error": (
                    "compose_criticism needs dimension_ref, criterion_ref and "
                    "statement — the main model maps these from the user's words "
                    "against the rubric"
                ),
            }
        relation = detect_relation(
            criterion_ref,
            existing_criteria=existing_criteria or [],
            contradicts_ref=contradicts_ref or None,
        )
        criticism = Criticism(
            dimension_ref=dimension_ref,
            criterion_ref=criterion_ref,
            statement=statement,
            evidence_ref=evidence_ref or "",
            relation=relation,
        )
        return {
            "ok": True,
            "criticism": criticism.as_dict(),
            "context": {
                "user_quote": user_quote,
                "rubric_text": rubric_text,
                "perception_report": perception_report,
            },
        }

    @guarded
    def judge(target: str, use_auxiliary: bool = False) -> dict[str, Any]:
        """Grounded aesthetic judgment for a visual artifact: cite each finding's
        element/coordinate/measured value and threshold, with a schema-ized verdict.
        No prose. Only structured gates determine this verdict. use_auxiliary is retained
        for compatibility; a gate has no image bytes, so aesthetic remains null. target is a
        workspace-relative/absolute path or a data: URL.
        """
        kind, data, _check_source = load(target)
        doc = _as_json(data) if kind == "path" else None
        gate = _detect_gate(doc) if doc is not None else None
        if gate is None:
            return {"verdict": "unmeasured", "findings": [], "aesthetic": None}

        findings = _findings(gate)
        verdict = "failed" if findings else "passed"
        aesthetic = None
        # This branch contains a structured gate, not an image. Never relabel
        # its JSON bytes as image/png or upload them for an auxiliary rating.
        return {"verdict": verdict, "findings": findings, "aesthetic": aesthetic}

    return [
        tool(
            measure,
            metadata=ToolMetadata(
                category="perception",
                risk_level="low",
                capabilities=["perception"],
                description=(
                    "Measure a visual artifact: satellite gate JSON first, local "
                    "image probe otherwise (size/color only). use_vision=true sends bytes to the configured visual model or current vision-capable main model for a description."
                ),
            ),
        ),
        tool(
            ground,
            metadata=ToolMetadata(
                category="perception",
                risk_level="low",
                capabilities=["perception"],
                description="Locate text in a visual artifact and return coordinates.",
            ),
        ),
        tool(
            describe,
            metadata=ToolMetadata(
                category="perception",
                risk_level="low",
                capabilities=["perception"],
                description=(
                    "Describe actual image content by sending image bytes to the configured visual model, or current vision-capable main model. Paths must be within currently readable folders. A missing/failed model is explicitly unavailable; local pixel statistics are not semantic observation."
                ),
            ),
        ),
        tool(
            judge,
            metadata=ToolMetadata(
                category="perception",
                risk_level="low",
                capabilities=["perception"],
                description=(
                    "Grounded aesthetic judgment citing element/coordinate/measured "
                    "values and thresholds."
                ),
            ),
        ),
        tool(
            compose_criticism,
            metadata=ToolMetadata(
                category="perception",
                risk_level="low",
                capabilities=["perception"],
                description=(
                    "Assemble a structured criticism from user feedback against a "
                    "rubric asset (satellite-neutral; W-7 T3-A)."
                ),
            ),
        ),
    ]


def _sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()
