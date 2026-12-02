"""Host-managed semantic evidence registry and structured review submission parser.

Eliminates brittle copy-pasting of opaque provider tool_call_id strings by assigning
short, deterministic, host-owned semantic evidence IDs (E1, E2, E3, ...) to every
verified tool observation, while preserving full bidirectional compatibility with
raw provider call IDs and strict fail-closed truthfulness on unverified citations.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

SUBMIT_REVIEW_REPORT_TOOL_NAME = "submit_review_report"
_SHORT_ID_RE = re.compile(r"^E([1-9][0-9]*)$")
_FENCE_RE = re.compile(r"```(?:[a-zA-Z0-9_-]+)?[ \t]*\r?\n(.*?)```", re.DOTALL)


def _sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", errors="replace")).hexdigest()


def _default_summaries(kind: str, tool_name: str, target_path: str) -> tuple[str, str]:
    target = (target_path or "").strip()
    short_target = target[:120]
    if kind == "source_read":
        return (
            f"读取交付稿「{short_target}」" if short_target else "读取交付稿源文件",
            f"Read draft source '{short_target}'" if short_target else "Read draft source",
        )
    if kind == "supplemental_read":
        return (
            f"读取补充材料「{short_target}」" if short_target else "读取补充材料",
            f"Read supplemental file '{short_target}'" if short_target else "Read supplemental file",
        )
    if kind == "command":
        return (
            f"执行核验命令：{short_target}" if short_target else "执行核验命令",
            f"Ran verification command: {short_target}" if short_target else "Ran verification command",
        )
    if kind == "project_preview":
        return (
            f"页面预览核验：{short_target}" if short_target else "页面预览核验",
            f"Preview check: {short_target}" if short_target else "Preview check",
        )
    label = tool_name or kind or "tool"
    return (
        f"工具核验（{label}）：{short_target}" if short_target else f"工具核验（{label}）",
        f"Tool check ({label}): {short_target}" if short_target else f"Tool check ({label})",
    )


@dataclass(frozen=True)
class EvidenceRecord:
    """One host-observed, unforgeable evidence entry captured from a real tool call."""

    short_id: str
    raw_call_id: str
    tool_name: str
    kind: str
    target_path: str = ""
    sha256: str = ""
    bytes: int = 0
    summary_zh: str = ""
    summary_en: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_catalog_entry(self) -> dict[str, Any]:
        return {
            "short_id": self.short_id,
            "raw_call_id": self.raw_call_id,
            "tool_name": self.tool_name,
            "kind": self.kind,
            "target_path": self.target_path,
            "sha256": self.sha256,
            "bytes": self.bytes,
            "summary_zh": self.summary_zh,
            "summary_en": self.summary_en,
        }

    def to_evidence_entry(self) -> dict[str, Any]:
        """Backwards-compatible entry for `assessment()["evidence"][raw_call_id]`."""
        entry: dict[str, Any] = dict(self.extra)
        entry.setdefault("kind", self.kind)
        if self.kind in {"source_read", "supplemental_read"} and self.target_path:
            entry.setdefault("path", self.target_path)
        entry["short_id"] = self.short_id
        entry["raw_call_id"] = self.raw_call_id
        entry["tool_name"] = self.tool_name
        entry["target_path"] = self.target_path
        entry["sha256"] = self.sha256
        entry["summary_zh"] = self.summary_zh
        entry["summary_en"] = self.summary_en
        if self.bytes:
            entry.setdefault("bytes", self.bytes)
        return entry


class ReviewEvidenceRegistry:
    """Host-owned semantic registry assigning E1, E2, E3... to real tool executions."""

    def __init__(self) -> None:
        self._records: list[EvidenceRecord] = []
        self._by_short: dict[str, EvidenceRecord] = {}
        self._by_raw: dict[str, EvidenceRecord] = {}
        self._next_ordinal: int = 1

    def __len__(self) -> int:
        return len(self._records)

    def __bool__(self) -> bool:
        return bool(self._records)

    @property
    def records(self) -> tuple[EvidenceRecord, ...]:
        return tuple(self._records)

    def _allocate_short_id(self, preferred: Optional[str] = None) -> str:
        if isinstance(preferred, str):
            norm = preferred.strip().upper()
            match = _SHORT_ID_RE.fullmatch(norm)
            if match and norm not in self._by_short:
                ordinal = int(match.group(1))
                if ordinal >= self._next_ordinal:
                    self._next_ordinal = ordinal + 1
                return norm
        while True:
            candidate = f"E{self._next_ordinal}"
            self._next_ordinal += 1
            if candidate not in self._by_short:
                return candidate

    def register(
        self,
        raw_call_id: str,
        *,
        tool_name: str,
        kind: str,
        target_path: str = "",
        sha256: str = "",
        size_bytes: int = 0,
        summary_zh: str = "",
        summary_en: str = "",
        extra: Optional[Mapping[str, Any]] = None,
        preferred_short_id: Optional[str] = None,
    ) -> EvidenceRecord:
        if not isinstance(raw_call_id, str) or not raw_call_id.strip():
            raise ValueError("raw_call_id must be a non-empty string")
        existing = self._by_raw.get(raw_call_id)
        if existing is not None:
            return existing
        short_id = self._allocate_short_id(preferred_short_id)
        default_zh, default_en = _default_summaries(kind, tool_name, target_path)
        extra_dict = dict(extra or {})
        computed_sha = str(sha256 or "").strip()
        if not computed_sha:
            if kind == "command":
                computed_sha = _sha256_text(
                    f"{extra_dict.get('command', target_path)}\n{extra_dict.get('output', '')}"
                )
            elif kind == "project_preview":
                computed_sha = _sha256_text(
                    f"{extra_dict.get('url', '')}\n{extra_dict.get('observed_text', '')}"
                )
        record = EvidenceRecord(
            short_id=short_id,
            raw_call_id=raw_call_id,
            tool_name=str(tool_name or kind),
            kind=str(kind),
            target_path=str(target_path or ""),
            sha256=computed_sha,
            bytes=int(size_bytes) if isinstance(size_bytes, int) and size_bytes >= 0 else 0,
            summary_zh=summary_zh.strip() or default_zh,
            summary_en=summary_en.strip() or default_en,
            extra=extra_dict,
        )
        self._records.append(record)
        self._by_short[record.short_id] = record
        self._by_raw[record.raw_call_id] = record
        return record

    def resolve(self, ref: Any) -> Optional[EvidenceRecord]:
        """Resolve either a semantic short ID (E1/e1) or an exact raw provider call ID.

        Strictly fail-closed: unknown IDs, descriptions, or malformed tokens return None.
        """
        if not isinstance(ref, str):
            return None
        cleaned = ref.strip()
        if not cleaned:
            return None
        if cleaned in self._by_raw:
            return self._by_raw[cleaned]
        upper = cleaned.upper()
        if _SHORT_ID_RE.fullmatch(upper):
            return self._by_short.get(upper)
        return None

    def resolve_to_raw_call_id(self, ref: Any) -> Optional[str]:
        record = self.resolve(ref)
        return record.raw_call_id if record is not None else None

    def resolve_to_short_id(self, ref: Any) -> Optional[str]:
        record = self.resolve(ref)
        return record.short_id if record is not None else None

    def resolve_ids(self, refs: Sequence[Any]) -> tuple[list[str], list[str], list[str]]:
        """Resolve a sequence of cited IDs into (raw_ids, short_ids, unresolved_refs)."""
        resolved_raw: list[str] = []
        resolved_short: list[str] = []
        unresolved: list[str] = []
        seen_raw: set[str] = set()
        for item in refs:
            record = self.resolve(item)
            if record is None:
                unresolved.append(str(item) if isinstance(item, str) else repr(item))
                continue
            if record.raw_call_id not in seen_raw:
                seen_raw.add(record.raw_call_id)
                resolved_raw.append(record.raw_call_id)
                resolved_short.append(record.short_id)
        return resolved_raw, resolved_short, unresolved

    def to_catalog(self) -> list[dict[str, Any]]:
        return [record.to_catalog_entry() for record in self._records]

    def to_evidence_map(self) -> dict[str, dict[str, Any]]:
        return {record.raw_call_id: record.to_evidence_entry() for record in self._records}

    def to_short_id_map(self) -> dict[str, str]:
        return {record.short_id: record.raw_call_id for record in self._records}

    def to_raw_id_map(self) -> dict[str, str]:
        return {record.raw_call_id: record.short_id for record in self._records}

    def format_catalog_prompt(self, lang: str = "zh", *, include_raw_ids: bool = True) -> str:
        """Render a compact, model-friendly evidence catalog for reviewer prompts."""
        if not self._records:
            return ""
        lines: list[str] = []
        for record in self._records:
            sha_preview = f" · sha256:{record.sha256[:12]}" if record.sha256 else ""
            if lang == "en":
                detail = record.summary_en
                if include_raw_ids:
                    lines.append(
                        f"- {record.raw_call_id} (short ID {record.short_id} · {record.kind}: {detail}{sha_preview})"
                    )
                else:
                    lines.append(f"- {record.short_id} ({record.kind}: {detail}{sha_preview})")
            else:
                detail = record.summary_zh
                if include_raw_ids:
                    lines.append(
                        f"- {record.raw_call_id}（短编号 {record.short_id} · {record.kind}：{detail}{sha_preview}）"
                    )
                else:
                    lines.append(f"- {record.short_id}（{record.kind}：{detail}{sha_preview}）")
        if lang == "en":
            header = (
                "Verified host evidence catalog for this review (cite short IDs like E1/E2 "
                "or exact raw call IDs in evidence_ids; never invent IDs):"
            )
        else:
            header = (
                "本次复核真实留下的证据编号（evidence_ids 推荐直接写短编号 E1/E2，也可写原调用编号，"
                "只能从下面这些里选，不要写描述）："
            )
        return header + "\n" + "\n".join(lines)

    @classmethod
    def from_evidence_dict(cls, evidence: Optional[Mapping[str, Any]]) -> "ReviewEvidenceRegistry":
        """Build a deterministic registry from an existing `evidence` mapping."""
        registry = cls()
        if not isinstance(evidence, Mapping):
            return registry
        for raw_key, entry in evidence.items():
            if not isinstance(raw_key, str) or not raw_key.strip() or not isinstance(entry, Mapping):
                continue
            kind = str(entry.get("kind") or "")
            tool_name = str(entry.get("tool_name") or {
                "source_read": "read_file",
                "supplemental_read": "read_file",
                "command": "run_shell",
                "project_preview": "project_preview",
            }.get(kind, kind or "tool"))
            target_path = str(
                entry.get("target_path")
                or entry.get("path")
                or entry.get("command")
                or entry.get("target")
                or ""
            ).strip()
            registry.register(
                raw_key,
                tool_name=tool_name,
                kind=kind,
                target_path=target_path,
                sha256=str(entry.get("sha256") or ""),
                size_bytes=entry.get("bytes") if isinstance(entry.get("bytes"), int) else 0,
                summary_zh=str(entry.get("summary_zh") or ""),
                summary_en=str(entry.get("summary_en") or ""),
                extra=entry,
                preferred_short_id=entry.get("short_id") if isinstance(entry.get("short_id"), str) else None,
            )
        return registry


def submit_review_report_tool_schema() -> dict[str, Any]:
    """Structured tool definition allowing reviewers to submit evidence-bound assessments cleanly."""
    return {
        "type": "function",
        "function": {
            "name": SUBMIT_REVIEW_REPORT_TOOL_NAME,
            "description": (
                "Submit the structured independent review assessment referencing host-assigned "
                "evidence IDs (E1, E2, ...) from real read/verification tool observations."
            ),
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "required": ["verdict", "checks", "findings"],
                "properties": {
                    "verdict": {
                        "type": "string",
                        "enum": ["pass", "fail", "unverified"],
                        "description": "Overall independent review verdict.",
                    },
                    "checks": {
                        "type": "array",
                        "description": "Criterion-by-criterion verification items covering all task criteria.",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["criterion", "method", "expected", "observed", "evidence_ids"],
                            "properties": {
                                "criterion": {"type": "string", "minLength": 1},
                                "method": {"type": "string", "enum": ["execution", "inspection"]},
                                "expected": {"type": "string", "minLength": 1},
                                "observed": {"type": "string", "minLength": 1},
                                "evidence_ids": {
                                    "type": "array",
                                    "items": {"type": "string", "minLength": 1},
                                    "description": "Host evidence IDs (e.g. ['E1', 'E2']) supporting this check.",
                                },
                            },
                        },
                    },
                    "findings": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Concrete issues, gaps, or remaining points for the project owner.",
                    },
                    "withdrawn_checks": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["criterion", "reason"],
                            "properties": {
                                "criterion": {"type": "string", "minLength": 1},
                                "reason": {"type": "string", "minLength": 1},
                            },
                        },
                    },
                    "summary": {
                        "type": "string",
                        "description": "Optional brief human-readable summary of the review.",
                    },
                },
            },
        },
    }


def _iter_balanced_json_objects(text: str) -> list[str]:
    """Extract balanced `{...}` spans while respecting JSON string literals and escapes."""
    objects: list[str] = []
    length = len(text)
    index = 0
    while index < length:
        if text[index] != "{":
            index += 1
            continue
        depth = 0
        in_string = False
        escaped = False
        end = -1
        for pos in range(index, length):
            ch = text[pos]
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = pos
                    break
        if end != -1:
            objects.append(text[index:end + 1])
            index = end + 1
        else:
            index += 1
    return objects


def _looks_like_review_report(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    return "checks" in obj or "verdict" in obj


def extract_submit_review_tool_call(messages: Optional[Sequence[Mapping[str, Any]]]) -> Optional[dict[str, Any]]:
    """Return the latest structured `submit_review_report` tool call arguments, if any."""
    if not messages:
        return None
    for message in reversed(messages):
        if not isinstance(message, Mapping) or message.get("role") != "assistant":
            continue
        tool_calls = message.get("tool_calls") or []
        if not isinstance(tool_calls, Sequence):
            continue
        for call in reversed(tool_calls):
            if not isinstance(call, Mapping):
                continue
            function = call.get("function")
            if not isinstance(function, Mapping) or function.get("name") != SUBMIT_REVIEW_REPORT_TOOL_NAME:
                continue
            raw_args = function.get("arguments", {})
            if isinstance(raw_args, str):
                try:
                    raw_args = json.loads(raw_args)
                except (ValueError, TypeError):
                    continue
            if isinstance(raw_args, dict):
                return raw_args
    return None


def parse_review_report(
    reply: Any,
    messages: Optional[Sequence[Mapping[str, Any]]] = None,
) -> tuple[dict[str, Any], str]:
    """Parse a structured review report from JSON text, fenced Markdown, prose, or tool call.

    Returns ``(payload, source)`` where ``source`` is one of:
    ``"text_json"``, ``"fenced_json"``, ``"embedded_json"``, ``"tool_call"``, ``"none"``.
    Never fabricates fields or relaxes validation of the report's contents.
    """
    text = str(reply or "").strip()
    fallback_dict: Optional[tuple[dict[str, Any], str]] = None

    if text:
        # 1. Whole reply parses directly as one JSON object
        try:
            direct = json.loads(text)
        except (ValueError, TypeError):
            direct = None
        if isinstance(direct, dict):
            if _looks_like_review_report(direct):
                return direct, "text_json"
            fallback_dict = (direct, "text_json")

        # 2. Any fenced code block (```json ... ``` or ``` ... ```), preferring review-shaped dicts
        for match in _FENCE_RE.finditer(text):
            fenced_body = match.group(1).strip()
            if not fenced_body:
                continue
            try:
                parsed = json.loads(fenced_body)
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, dict):
                if _looks_like_review_report(parsed):
                    return parsed, "fenced_json"
                if fallback_dict is None:
                    fallback_dict = (parsed, "fenced_json")
            else:
                for span in _iter_balanced_json_objects(fenced_body):
                    try:
                        nested = json.loads(span)
                    except (ValueError, TypeError):
                        continue
                    if isinstance(nested, dict):
                        if _looks_like_review_report(nested):
                            return nested, "fenced_json"
                        if fallback_dict is None:
                            fallback_dict = (nested, "fenced_json")

        # 3. String-aware brace-balanced JSON objects anywhere in prose
        for span in _iter_balanced_json_objects(text):
            try:
                parsed = json.loads(span)
            except (ValueError, TypeError):
                continue
            if isinstance(parsed, dict):
                if _looks_like_review_report(parsed):
                    return parsed, "embedded_json"
                if fallback_dict is None:
                    fallback_dict = (parsed, "embedded_json")

    # 4. Structured `submit_review_report` tool call in messages
    tool_payload = extract_submit_review_tool_call(messages)
    if tool_payload is not None:
        return tool_payload, "tool_call"

    if fallback_dict is not None:
        return fallback_dict
    return {}, "none"


def normalize_checks_for_comparison(
    checks: Any,
    short_to_raw: Optional[Mapping[str, str]] = None,
) -> Any:
    """Normalize evidence_ids in checks via a short_id -> raw_call_id map for exact scope comparison."""
    if not isinstance(checks, list):
        return checks
    mapping = {str(k).strip().upper(): v for k, v in (short_to_raw or {}).items() if isinstance(v, str)}
    normalized = []
    for row in checks:
        if not isinstance(row, dict):
            normalized.append(row)
            continue
        copy_row = dict(row)
        raw_ids = copy_row.get("evidence_ids")
        if isinstance(raw_ids, list):
            resolved: list[Any] = []
            seen: set[str] = set()
            for item in raw_ids:
                if isinstance(item, str):
                    cleaned = item.strip()
                    mapped = mapping.get(cleaned.upper(), cleaned)
                    if mapped not in seen:
                        seen.add(mapped)
                        resolved.append(mapped)
                else:
                    resolved.append(item)
            copy_row["evidence_ids"] = resolved
        normalized.append(copy_row)
    return normalized
