"""W-8b evidence privacy and portability scan.

Ensures committed E2E evidence under ``e2e-evidence/w8b-code2ppt-*/`` contains
no machine-bound absolute paths, no credentials, and no provider payloads that
would prevent another machine from interpreting the evidence.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_GLOB = "e2e-evidence/w8b-code2ppt-*/"

_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|secret[_-]?key|private[_-]?key|password|passwd|"
    r"access[_-]?token|auth[_-]?token|bearer\s+[a-z0-9_\-]{20,})\b"
)
_SECRET_FALSE_POSITIVES = {"max_tokens", "tokens", "token_usage", "cache_token"}
_PATH_RE = re.compile(r"(?:/Users/[^/]+|/home/[^/]+|C:\\\\Users\\\\[^\\]+)")


def _evidence_dirs() -> list[Path]:
    return [p for p in ROOT.glob(EVIDENCE_GLOB) if p.is_dir()]


def _committed_json_files(ev: Path) -> list[Path]:
    """Files at the evidence directory root that are intended to be committed.

    Generated artifacts under ignored subdirs (project/, work-e2e-workspace/,
    code2ppt-ab7ce3b/, resilience-workspace/) are excluded because they are
    machine-bound and listed in ``.gitignore``.
    """
    return [p for p in ev.glob("*.json") if p.is_file()]


@pytest.mark.skipif(not _evidence_dirs(), reason="no W-8b evidence directories")
def test_evidence_json_contains_no_absolute_paths():
    bad: list[tuple[str, str]] = []
    for ev in _evidence_dirs():
        for p in _committed_json_files(ev):
            text = p.read_text(encoding="utf-8")
            for m in _PATH_RE.finditer(text):
                bad.append((str(p.relative_to(ROOT)), m.group(0)))
    assert not bad, f"absolute paths found in evidence: {bad[:10]}"


@pytest.mark.skipif(not _evidence_dirs(), reason="no W-8b evidence directories")
def test_evidence_json_contains_no_secret_keywords():
    bad: list[tuple[str, str]] = []
    for ev in _evidence_dirs():
        for p in _committed_json_files(ev):
            text = p.read_text(encoding="utf-8")
            for m in _SECRET_RE.finditer(text):
                token = m.group(0).lower().replace(" ", "_")
                if token in _SECRET_FALSE_POSITIVES:
                    continue
                bad.append((str(p.relative_to(ROOT)), m.group(0)))
    assert not bad, f"secret-like strings found in evidence: {bad[:10]}"


@pytest.mark.skipif(not _evidence_dirs(), reason="no W-8b evidence directories")
def test_evidence_index_references_relative_paths():
    for ev in _evidence_dirs():
        index = ev / "index.json"
        if not index.is_file():
            continue
        data = json.loads(index.read_text(encoding="utf-8"))
        for report in data.get("reports", []):
            path = report.get("path", "")
            assert not os.path.isabs(path), f"index report path is absolute: {path}"
        for artifact in data.get("artifacts", []):
            path = artifact.get("path", "")
            assert not os.path.isabs(path), f"index artifact path is absolute: {path}"
