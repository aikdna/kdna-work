"""Verify supported, source-bound assertions about an exact saved text version."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any


_CLAUSE_BREAK = re.compile(r"[\r\n，。；！？,;!?]|\.(?=\s|$)")
_SENTENCE_BREAK = re.compile(r"[\r\n。；！？;!?]|\.(?=\s|$)")
_CHINESE_DIGITS = dict(zip("零一二三四五六七八九", range(10)))
_ENGLISH_ORDINALS = {
    name: index for index, name in enumerate(
        "first second third fourth fifth sixth seventh eighth ninth tenth".split(), 1
    )
}
_ABSOLUTE_LINE = re.compile(
    r"第\s*(?P<zh>\d+|[零一二三四五六七八九十百千]+)\s*(?:个\s*)?(?:非空\s*)?行"
    r"|\bline\s+(?P<line>\d+)\b"
    r"|\b(?P<en>first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+(?:st|nd|rd|th))"
    r"\s+(?:non[- ]?blank\s+)?line\b",
    re.IGNORECASE,
)
_BEFORE = re.compile(r"\bbefore\b|先于|之前|早于", re.IGNORECASE)
_AFTER = re.compile(r"\bafter\b|后于|之后|晚于", re.IGNORECASE)
_RELATIVE_DAY = re.compile(
    r"\b(?:today|tonight|tomorrow|yesterday)\b|今天|今日|今晚|今夜|明天|明日|明晚|昨天|昨日",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?", re.ASCII)
_CLOCK = re.compile(
    r"(?<![\d:：])(?:(0?[1-9]|1[0-2])(?:[:：]([0-5]\d))?[ \t]*([ap])\.?m\.?\b"
    r"|([01]?\d|2[0-3])[:：]([0-5]\d))(?![\d:：])",
    re.IGNORECASE,
)
_CHINESE_CLOCK = re.compile(
    r"(早上|上午|下午|傍晚|晚上|晚)\s*(\d{1,2}|[一二三四五六七八九十]{1,3})点(半|[0-5]?\d分)?"
    r"(?![一二三四五六七八九十\d])"
)
_IDENTIFIER = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z]+(?:[-_][A-Za-z]+)*[-_]?\d+(?![A-Za-z0-9_-])")
_LABEL_PREFIX = re.compile(r"^(?:(?:put|place|keep|show|write|include|display|list)\s+)?(?:the|a|an)\s+", re.I)
_LABEL_TAIL = re.compile(r"\s+(?:on|in|at)(?:\s+the)?$", re.I)
_QUOTED_LABEL = re.compile(r'[「『“"]([^」』”"]{3,96})[」』”"]')
_GENERIC_LABELS = frozenset({"date", "item", "line", "text", "time", "value"})
_VALUE_LABEL_TAIL = re.compile(r"\s+(?:is|are|was|were|equals?|weighs|measures)$", re.I)
_UNSUPPORTED_CONSTRAINT = re.compile(
    r"\b(?:not|never|at least|at most|no earlier than|no later than)\b|不要|不得|不能|勿|至少|至多|最多",
    re.IGNORECASE,
)
_LINE_DIRECTIVE = re.compile(
    r"(?:put|place|keep|move|show|write|include|display|list)\s+(.+?)\s+(?:on|in|at|to)\s+(?:the\s+)?",
    re.IGNORECASE,
)
_LINE_DIRECTIVE_ZH = re.compile(r"(?:把)?(.+?)(?:挪到|移到|移至|放在|放到|写在|置于|列在|标在)")
_HISTORICAL = re.compile(
    r"\b(?:archive[ds]?|earlier|previous(?:ly)?|example|last time|history|old log)\b|上回|上次|此前|过去|旧稿|历史|示例",
    re.IGNORECASE,
)
_CONDITIONAL = re.compile(r"\b(?:if|when|unless|except|only if)\b|如果|除非|仅当|时(?:不|要|应|则|[:：])", re.I)
_COMPOUND_CONDITION = re.compile(r"\b(?:and|unless|except)\b|而且|并且|同时|除非|且", re.I)
_ASSERTED_STATUS = re.compile(r"(?<![未无尚是])(?:已经|已)([\u3400-\u9fff]{2,8})(?=$|[、，,])")
_WEEKDAY_TEXT = re.compile(r"(?:星期|周)([一二三四五六日天])")
_WEEKDAY_SUFFIX = re.compile(_WEEKDAY_TEXT.pattern + r"\s*$")
_WEEKDAY_PREFIX = re.compile(r"^" + _WEEKDAY_TEXT.pattern + r"\s*")
_CIVIL_DATE = re.compile(r"(?<!\d)(\d{4})\s*(?:年\s*|[-/])(\d{1,2})\s*(?:月\s*|[-/])(\d{1,2})\s*日?(?!\d)")
_MAX_CHECKS = 12
_MAX_QUOTE = 600


@dataclass(frozen=True)
class Finding:
    source: str
    requirement: str
    kind: str
    expected: int | str | None
    observed: int | str | None
    evidence: str
    line: int | None
    verdict: str
    other_evidence: str = ""
    other_line: int | None = None
    boundary_id: str = ""
    applicability: str = ""
    evidence_anchor: str = ""
    other_anchor: str = ""
    derived_from_saved_version: bool = False

    @property
    def criterion(self):
        return self.source, self.boundary_id, self.requirement, self.kind, self.expected


def nonblank_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def review_sources(judgment: str, user: dict[str, Any]) -> dict[str, tuple[str, ...]]:
    judgment = re.sub(r"</?task-judgment-context(?:\s[^>]*)?>", "", judgment)
    content = user.get("content")
    if isinstance(content, str):
        return {"judgment": (judgment,), "request": (content,), "material": ()}
    parts = content if isinstance(content, list) else []
    display = user.get("_display")
    attachments = display.get("attachments") if isinstance(display, dict) else None
    indices = {
        ref["part_index"] for ref in (attachments if isinstance(attachments, list) else ())
        if isinstance(ref, dict) and type(ref.get("part_index")) is int and ref.get("kind") == "text"
    }
    request, material = [], []
    for index, part in enumerate(parts):
        text = part.get("text") if isinstance(part, dict) and part.get("type") == "text" else None
        if not isinstance(text, str):
            continue
        if index in indices:
            _, begin, body = text.partition("\n[Begin attached text]\n")
            if begin and body.endswith("\n[End attached text]"):
                material.append(body.removesuffix("\n[End attached text]"))
        elif not text.startswith("[Attached text file: "):
            request.append(text)
    return {"judgment": (judgment,), "request": tuple(request), "material": tuple(material)}


def _han_number(text: str) -> int:
    value, digit = 0, 0
    for char in text:
        if char in _CHINESE_DIGITS:
            digit = _CHINESE_DIGITS[char]
        else:
            value += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            digit = 0
    return value + digit


def _ordinals(clause: str) -> set[int]:
    positions = set()
    for match in _ABSOLUTE_LINE.finditer(clause):
        zh, line, en = match.groups()
        if zh and not zh.isdecimal():
            positions.add(_han_number(zh))
        elif en and en.lower() in _ENGLISH_ORDINALS:
            positions.add(_ENGLISH_ORDINALS[en.lower()])
        else:
            digits = zh or line or en[:-2]
            if len(digits) <= 8:
                positions.add(int(digits))
    return positions


def _line_is_reference(clause: str) -> bool:
    return any(
        re.search(r"\b(?:before|after)\s+(?:the\s+)?$", clause[:match.start()], re.IGNORECASE)
        or re.match(r"\s*(?:之前|之后|以前|以后|以内|以外)", clause[match.end():])
        for match in _ABSOLUTE_LINE.finditer(clause)
    )


def _clause(texts: tuple[str, ...], quote: str) -> str:
    if not quote or len(quote) > _MAX_QUOTE:
        return ""
    candidates = {
        passage.strip() for text in texts for passage in _CLAUSE_BREAK.split(text)
        if quote in passage and len(passage.strip()) <= _MAX_QUOTE
    }
    return next(iter(candidates)) if len(candidates) == 1 else ""


def _located(lines: list[str], evidence: str) -> int | None:
    if not evidence or not evidence.strip() or len(evidence) > _MAX_QUOTE:
        return None
    hits = [index for index, line in enumerate(lines, 1) if evidence in line]
    return hits[0] if len(hits) == 1 else None


def _values(text: str) -> set[tuple[str, str]]:
    values = {("identifier", match[0].casefold()) for match in _IDENTIFIER.finditer(text)}
    for hour12, minute12, meridiem, hour24, minute24 in _CLOCK.findall(text):
        hour = int(hour24) if hour24 else int(hour12) % 12 + 12 * (meridiem.lower() == "p")
        minute = int(minute12 or minute24 or "0")
        values.add(("clock", f"{hour:02d}:{minute:02d}"))
    for daypart, hour_text, minute_text in _CHINESE_CLOCK.findall(text):
        hour = int(hour_text) if hour_text.isdecimal() else _han_number(hour_text)
        if 1 <= hour <= 12:
            hour = hour % 12 + 12 * (daypart not in {"早上", "上午"})
            minute = 30 if minute_text == "半" else int(minute_text.rstrip("分") or "0")
            values.add(("clock", f"{hour:02d}:{minute:02d}"))
    return values


def _label(subject: str) -> str:
    quoted = _QUOTED_LABEL.findall(subject)
    if quoted:
        return quoted[0].strip().casefold() if len(quoted) == 1 else ""
    text = _LABEL_PREFIX.sub("", _LABEL_TAIL.sub("", subject.strip())).strip().casefold()
    return text if re.fullmatch(r"[a-z][a-z -]{2,80}", text) else ""


def _mentions(label: str, text: str) -> bool:
    return bool(re.search(r"(?<![A-Za-z0-9])" + re.escape(label) + r"(?![A-Za-z0-9])", text.casefold()))


def _mentions_anchor(anchor: tuple[str, str], text: str) -> bool:
    return _mentions(anchor[1], text) if anchor[0] == "label" else anchor in _values(text)


def _unique_anchor(anchor: tuple[str, str], evidence: str, lines: list[str], line: int) -> str:
    if not _mentions_anchor(anchor, evidence):
        return ""
    found = [index for index, text in enumerate(lines, 1) if _mentions_anchor(anchor, text)]
    return ":".join(anchor) if found == [line] else ""


def _shared_anchor(subject: str, evidence: str, current: tuple[str, ...],
                   lines: list[str], line: int | None) -> str:
    """Bind the cited passage to a recognizable subject, independently of its ordinal."""
    if line is None:
        return ""
    values = _values(subject)
    if not values:
        label = _label(subject)
        if not label:
            return ""
        values = {
            value for material in current for clause in _CLAUSE_BREAK.split(material)
            if _mentions(label, clause) for value in _values(clause)
        }
        if not values and label not in _GENERIC_LABELS:
            values = {("label", label)}
    if len(values) != 1:
        return ""
    [anchor] = values
    if anchor[0] == "clock" and not any(_mentions_anchor(anchor, material) for material in current):
        return ""
    return _unique_anchor(anchor, evidence, lines, line)


def _line_directive(clause: str):
    if (not clause or len(clause) > _MAX_QUOTE or _HISTORICAL.search(clause)
            or _UNSUPPORTED_CONSTRAINT.search(clause) or _line_is_reference(clause)):
        return None
    placements = list(_ABSOLUTE_LINE.finditer(clause))
    if len(placements) != 1:
        return None
    [position] = placements
    numbers = _ordinals(clause)
    if not numbers or clause[position.end():].strip():
        return None
    instruction = clause[:position.start()]
    directive = _LINE_DIRECTIVE.fullmatch(instruction) or _LINE_DIRECTIVE_ZH.fullmatch(instruction)
    return (directive[1].strip(), next(iter(numbers))) if directive else None


def _single_clock(text: str):
    hits = [match.group() for pattern in (_CLOCK, _CHINESE_CLOCK) for match in pattern.finditer(text)]
    if len(hits) != 1:
        return None
    return next((anchor for anchor in _values(hits[0]) if anchor[0] == "clock"), None)


def _clock_qualifier(subject: str) -> str:
    match = _CLOCK.search(subject) or _CHINESE_CLOCK.search(subject)
    if match is None:
        return ""
    prefix = _WEEKDAY_SUFFIX.sub("", subject[:match.start()]).strip()
    if re.fullmatch(r"[\u3400-\u9fff]{2,24}", prefix):
        return prefix
    label = _label(prefix)
    return label if label not in _GENERIC_LABELS else ""


def _qualifies_clock(text: str, label: str, anchor: tuple[str, str]) -> bool:
    match = _CLOCK.search(text) or _CHINESE_CLOCK.search(text)
    if match is None or _single_clock(text) != anchor:
        return False
    prefix = text[:match.start()].strip(" \t:#：=*")
    if re.fullmatch(r"[\u3400-\u9fff]{2,24}", label):
        if not prefix.startswith(label):
            return False
        qualifier = _WEEKDAY_TEXT.sub("", _CIVIL_DATE.sub("", _RELATIVE_DAY.sub("", prefix[len(label):])))
        return not qualifier.strip(" \t()（）")
    return _label(_VALUE_LABEL_TAIL.sub("", prefix)) == label


def _current_sentences(text: str):
    for sentence in _SENTENCE_BREAK.split(text):
        sentence = sentence.strip()
        if _HISTORICAL.search(sentence):
            if sentence.endswith((":", "：")):
                break
            continue
        if sentence and len(sentence) <= _MAX_QUOTE:
            yield sentence


def _asserts_status(status: str):
    return re.compile(r"(?<![未无尚])(?:已经|已)" + re.escape(status) + r"(?=\s*(?:$|[、，,]))")


def _material_facts(current: tuple[str, ...], status: str):
    asserted = _asserts_status(status) if status else None
    for material in current:
        for sentence in _current_sentences(material):
            if asserted is not None and not asserted.search(sentence):
                continue
            for clause in _CLAUSE_BREAK.split(sentence):
                if clause.strip():
                    yield clause.strip(), sentence


def _matches_named_field(text: str, label: str) -> bool:
    ids = list(_IDENTIFIER.finditer(text))
    if len(ids) != 1:
        return False
    prefix = text[:ids[0].start()].strip(" \t:#：=*")
    return _label(_VALUE_LABEL_TAIL.sub("", prefix)) == label and not _UNSUPPORTED_CONSTRAINT.search(text)


def _status_subject(source: str, status: str) -> str:
    if not status:
        return ""
    claims = [clause[:match.start()].strip() for clause in _CLAUSE_BREAK.split(source)
              if (match := _asserts_status(status).search(clause))]
    if len(claims) != 1:
        return ""
    [claim] = claims
    dates = list(_CIVIL_DATE.finditer(claim))
    if len(dates) == 1:
        claim = _WEEKDAY_PREFIX.sub("", claim[dates[0].end():].strip()).removeprefix("的")
    tail = re.search(r"[\u3400-\u9fff]{2,32}$", claim)
    return tail[0] if tail else ""


def _clock_identity_matches(subject: str, source: str, evidence: str, title: str, status: str,
                            label: str, clock: tuple[str, str], identifier: tuple[str, str]) -> bool:
    source_subject = _status_subject(source, status)
    if not source_subject or not any(_mentions(source_subject, passage) for passage in (evidence, title)):
        return False
    dates = _CIVIL_DATE.findall(source)
    if len(dates) != 1:
        return False
    match = _CHINESE_CLOCK.search(subject)
    weekday = _WEEKDAY_SUFFIX.search(subject[:match.start()]) if match else None
    if weekday:
        try:
            actual_day = date(*map(int, dates[0])).weekday()
        except ValueError:
            return False
        if "一二三四五六日".index(weekday[1].replace("天", "日")) != actual_day:
            return False
    return any(_qualifies_clock(clause, label, clock)
               and identifier in _values(clause) and _CIVIL_DATE.findall(clause) == dates
               for clause in _CLAUSE_BREAK.split(evidence))


def _bound_line(subject: str, status: str, current: tuple[str, ...], lines: list[str]):
    """Resolve a uniquely qualified subject in both the current source and saved file."""
    if not lines or _HISTORICAL.search(lines[0]):
        return None
    clock = _single_clock(subject)
    label = _clock_qualifier(subject) if clock else _label(subject)
    if not label or label in _GENERIC_LABELS:
        return None
    candidates = []
    for clause, source in _material_facts(current, status):
        identifiers = {anchor for anchor in _values(clause) if anchor[0] == "identifier"}
        same_subject = _qualifies_clock(clause, label, clock) if clock else _matches_named_field(clause, label)
        if same_subject:
            candidates.append((identifiers, source))
    if len(candidates) != 1:
        return None
    [(identifiers, source)] = candidates
    if len(identifiers) != 1:
        return None
    [identifier] = identifiers
    hit = clock or identifier
    hits = [(index, line) for index, line in enumerate(lines, 1) if _mentions_anchor(hit, line)]
    if len(hits) != 1:
        return None
    [(index, evidence)] = hits
    observed_ids = {anchor for anchor in _values(evidence) if anchor[0] == "identifier"}
    if (observed_ids != identifiers or len(_IDENTIFIER.findall(evidence)) != 1
            or len(evidence) > _MAX_QUOTE or _HISTORICAL.search(evidence)):
        return None
    if clock:
        matches = _clock_identity_matches(subject, source, evidence, lines[0], status, label, clock, identifier)
    else:
        matches = _matches_named_field(evidence, label)
    if not matches:
        return None
    anchor = _shared_anchor(subject, evidence, current, lines, index)
    return (index, evidence, source, anchor) if anchor else None


def _independent_positions(boundaries, current, lines):
    for boundary in boundaries:
        if boundary["requires_exception_check"]:
            continue
        for sentence in _current_sentences(boundary["statement"]):
            separator = re.search(r"[:：]", sentence)
            status = ""
            if separator and _CONDITIONAL.search(prefix := sentence[:separator.start()]):
                statuses = _ASSERTED_STATUS.findall(prefix)
                if len(statuses) != 1 or _COMPOUND_CONDITION.search(prefix):
                    continue
                [status] = statuses
                sentence = sentence[separator.end():]
            elif _CONDITIONAL.search(sentence):
                continue
            for clause in _CLAUSE_BREAK.split(sentence):
                clause = clause.strip()
                directive = _line_directive(clause)
                if directive is None:
                    continue
                subject, expected = directive
                bound = _bound_line(subject, status, current, lines)
                if bound is None or not 1 <= expected <= len(lines):
                    continue
                index, evidence, source, anchor = bound
                yield Finding(
                    "judgment", clause, "line", expected, index, evidence, index,
                    "match" if index == expected else "conflict",
                    boundary_id=boundary["id"], applicability=source, evidence_anchor=anchor,
                    derived_from_saved_version=True,
                )


def _value_in(token: Any, phrase: str) -> str:
    if type(token) in (int, float):
        token = str(token)
    if not isinstance(token, str) or not token.strip() or len(token) > 96:
        return ""
    if _NUMBER.fullmatch(token):
        return token if re.search(r"(?<![\d.])" + re.escape(token) + r"(?![\d.])", phrase) else ""
    return token if token in phrase else ""


def _value_subject(token: str, unit: str, phrase: str) -> str:
    """Locate the subject next to a single value in the same cited clause."""
    if _NUMBER.fullmatch(token):
        if not 0 < len(unit) <= 16:
            return ""
        number, escaped_unit = _NUMBER.pattern, re.escape(unit)
        pattern = re.compile(
            rf"(?<![\w.+-])(?:({number})[ \t]*{escaped_unit}(?!\w)|"
            rf"{escaped_unit}[ \t]*({number})(?![\w.]))"
        )
    else:
        pattern = re.compile(re.escape(token))
    candidates = [(clause, match) for clause in _CLAUSE_BREAK.split(phrase) for match in pattern.finditer(clause)]
    if len(candidates) != 1:
        return ""
    [(clause, match)] = candidates
    amount = next((value for value in match.groups() if value is not None), match[0])
    if amount != token:
        return ""
    subject = clause[:match.start()].strip(" \t:：=")
    return _VALUE_LABEL_TAIL.sub("", subject)


def _shared_value_anchor(subject: str, observed_subject: str, evidence: str, lines: list[str], line: int) -> str:
    if not subject or not observed_subject:
        return ""
    expected_ids = {anchor for anchor in _values(subject) if anchor[0] == "identifier"}
    observed_ids = {anchor for anchor in _values(observed_subject) if anchor[0] == "identifier"}
    if expected_ids or observed_ids:
        expected_label = " ".join(_LABEL_PREFIX.sub("", subject.casefold()).split())
        observed_label = " ".join(_LABEL_PREFIX.sub("", observed_subject.casefold()).split())
        if len(expected_ids) != 1 or expected_ids != observed_ids or expected_label != observed_label:
            return ""
        [anchor] = expected_ids
    else:
        label = _label(subject)
        if not label or label in _GENERIC_LABELS or label != _label(observed_subject):
            return ""
        anchor = ("label", label)
    return _unique_anchor(anchor, evidence, lines, line)


def _string(row, key):
    value = row.get(key)
    return value if isinstance(value, str) else ""


def _verify(row, sources, lines, boundaries):
    source = _string(row, "source")
    quoted_rule = _string(row, "requirement")
    boundary_id, applicability, applies = "", "", True
    if source == "judgment" and boundaries:
        requested_id = _string(row, "boundary_id")
        candidates = [
            (item, clause)
            for item in boundaries
            if (not requested_id or requested_id == item["id"])
            and (clause := _clause((item["statement"],), quoted_rule))
        ]
        clause = ""
        if len(candidates) == 1:
            boundary, clause = candidates[0]
            boundary_id = boundary["id"]
            cited = _string(row, "applicability")
            if 0 < len(cited.strip()) <= _MAX_QUOTE and any(
                cited in material for material in (*sources.get("request", ()), *sources.get("material", ()))
            ):
                applicability = cited
            applies = bool(applicability) and not boundary["requires_exception_check"]
    else:
        clause = _clause(sources.get(source, ()), quoted_rule)
    evidence = _string(row, "evidence")
    line = _located(lines, evidence)
    kind = _string(row, "kind")
    finding = Finding(source, clause, kind, None, None, evidence if line else "", line, "pending",
                      boundary_id=boundary_id, applicability=applicability)
    if not clause or _UNSUPPORTED_CONSTRAINT.search(clause):
        return finding
    positions = _ordinals(clause)
    current = (*sources.get("request", ()), *sources.get("material", ()))
    position_applies = applies and (source == "request" or bool(boundary_id))
    if positions:
        if len(positions) != 1 or _line_is_reference(clause):
            return finding
        expected = next(iter(positions))
        if expected < 1:
            return finding
        subject = _ABSOLUTE_LINE.sub("", clause).strip()
        anchor = _shared_anchor(subject, evidence, current, lines, line)
        verdict = "pending" if not position_applies or not anchor else "match" if expected == line else "conflict"
        return replace(finding, kind="line", expected=expected, observed=line if anchor else None,
                       evidence_anchor=anchor, verdict=verdict)
    if not applies or line is None:
        return finding
    if kind == "order" and bool(_BEFORE.search(clause)) != bool(_AFTER.search(clause)):
        before = _BEFORE.search(clause)
        relative = before or _AFTER.search(clause)
        expected = "before" if before else "after"
        other = _string(row, "other_evidence")
        other_line = _located(lines, other)
        first_anchor = _shared_anchor(clause[:relative.start()], evidence, current, lines, line)
        other_anchor = _shared_anchor(clause[relative.end():], other, current, lines, other_line)
        if not first_anchor or not other_anchor or first_anchor == other_anchor:
            return replace(finding, expected=expected, other_evidence=other if other_line else "",
                           other_line=other_line, evidence_anchor=first_anchor, other_anchor=other_anchor)
        observed = "before" if line < other_line else "after" if line > other_line else "same"
        verdict = "pending" if not position_applies else "match" if expected == observed else "conflict"
        return replace(finding, expected=expected, observed=observed, other_evidence=other,
                       other_line=other_line, evidence_anchor=first_anchor, other_anchor=other_anchor,
                       verdict=verdict)
    if kind == "value" and source in {"request", "material"}:
        expected = _value_in(row.get("expected"), clause)
        observed = _value_in(row.get("observed"), evidence)
        unit = _string(row, "unit").strip()
        verdict = "pending"
        anchor = ""
        numeric = bool(_NUMBER.fullmatch(expected) and _NUMBER.fullmatch(observed))
        if expected and observed and (numeric or expected == observed):
            anchor = _shared_value_anchor(
                _value_subject(expected, unit, clause), _value_subject(observed, unit, evidence),
                evidence, lines, line,
            )
            if anchor:
                verdict = "conflict" if numeric and Decimal(expected) != Decimal(observed) else "match"
        return replace(finding, expected=expected or None, observed=observed if anchor else None,
                       evidence_anchor=anchor, verdict=verdict)
    return finding


def verify_review(report: str, sources: dict[str, tuple[str, ...]], text: str, *,
                  rendered_placement_required: bool = False,
                  boundaries: tuple[dict[str, Any], ...] = (),
                  previous: tuple[Finding, ...] = ()) -> tuple[Finding, ...]:
    if rendered_placement_required:
        return ()
    body = report.strip()
    if body.startswith("```json\n") and body.endswith("```"):
        body = body.removeprefix("```json\n").removesuffix("```")
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        payload = None
    rows = payload.get("checks") if isinstance(payload, dict) else None
    lines = nonblank_lines(text)
    findings = [_verify(row, sources, lines, boundaries) for row in rows if isinstance(row, dict)] if (
        isinstance(rows, list) and 0 < len(rows) <= _MAX_CHECKS
    ) else []
    by_criterion = {}
    for finding in findings:
        previous_finding = by_criterion.get(finding.criterion)
        by_criterion[finding.criterion] = (
            replace(finding, verdict="pending") if previous_finding not in (None, finding) else finding
        )
    current = (*sources.get("request", ()), *sources.get("material", ()))
    derived = {}
    for finding in _independent_positions(boundaries, current, lines):
        anchor = finding.evidence_anchor
        derived[anchor] = finding if anchor not in derived else None
    for finding in derived.values():
        if finding is None:
            continue
        reported = by_criterion.get(finding.criterion)
        if reported is None and len(by_criterion) >= _MAX_CHECKS:
            continue
        if reported is None or reported.verdict == "pending":
            by_criterion[finding.criterion] = finding
    findings = list(by_criterion.values())
    carried = {finding.criterion for finding in findings if finding.verdict != "pending"}
    findings.extend(
        replace(finding, observed=None, evidence="", line=None, verdict="pending",
                other_evidence="", other_line=None, evidence_anchor="", other_anchor="")
        for finding in previous
        if finding.verdict != "pending" and finding.criterion not in carried
    )
    grounded_days = {match[0].casefold() for material in current for match in _RELATIVE_DAY.finditer(material)}
    for line, text_line in enumerate(lines, 1):
        match = next(
            (item for item in _RELATIVE_DAY.finditer(text_line)
             if item[0].casefold() not in grounded_days), None
        )
        if match:
            findings.append(Finding("material", "", "relative_day", None, match[0],
                                    text_line, line, "pending"))
            if len(findings) >= _MAX_CHECKS:
                break
    return tuple(findings)


def covers_conflict(finding: Finding, text: str, original: str) -> bool:
    if finding.verdict != "conflict" or finding.line is None or finding.evidence not in original:
        return False
    physical = text.splitlines(keepends=True)
    nonblank = [index for index, line in enumerate(physical) if line.strip()]
    other = finding.line
    if finding.kind == "line" and isinstance(finding.expected, int):
        other = finding.expected
    elif finding.other_line is not None:
        other = finding.other_line
    first, last = sorted((finding.line, other))
    if not 1 <= first <= last <= len(nonblank):
        return False
    return original in "".join(physical[nonblank[first - 1]:nonblank[last - 1] + 1])
