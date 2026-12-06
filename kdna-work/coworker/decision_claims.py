"""Find and replace visible decision claims in a saved text or HTML delivery."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from html import escape, unescape
from html.parser import HTMLParser


_DATE = re.compile(
    r"\b(?:today|tomorrow|tonight|mon(?:days?)?|tue(?:s(?:days?)?)?|wed(?:nesdays?)?"
    r"|thu(?:rs?(?:days?)?)?|fri(?:days?)?|sat(?:urdays?)?|sun(?:days?)?"
    r"|(?:this|next) (?:week(?:end)?|month))\b"
    r"|(?:周|星期|礼拜)[一二三四五六日天]|今天|明天|今晚|明早|明日|后天|下周|本周"
    r"|(?<!\d)\d{1,2}\s*月\s*\d{1,2}\s*[日号]"
    r"|(?<!\d)(?:0?[1-9]|1[0-2])[/.-](?:0?[1-9]|[12]\d|3[01])(?!\d)"
    r"|(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?!\d)", re.IGNORECASE,
)
_CLOCK_TIME = re.compile(r"(?<!\d)(?:[01]?\d|2[0-3])[:：][0-5]\d(?!\d)")
_CLOCK_RANGE = re.compile(
    r"(?<!\d)(?:[01]?\d|2[0-3])[:：][0-5]\d\s*[-–—至到~]\s*(?:[01]?\d|2[0-3])[:：][0-5]\d(?!\d)"
)
_RECURRING_HOURS = re.compile(
    r"\b(?:daily|every\s+day|weekdays?|weekends?|mon(?:days?)?|tue(?:s(?:days?)?)?|wed(?:nesdays?)?"
    r"|thu(?:rs?(?:days?)?)?|fri(?:days?)?|sat(?:urdays?)?|sun(?:days?)?)\b"
    r"|每天|每日|每周|平日|周末|(?:周|星期|礼拜)[一二三四五六日天]",
    re.IGNORECASE,
)
_ACTION = re.compile(
    r"\b(?:go|visit|fly|leave|depart|arrive|board|book|reserve|pay|purchase|travel|tour|exhibitions?"
    r"|museums?|galleries?|venues?|flights?|trains?|appointments?)\b"
    r"|前往|出发|返程|抵达|参观|就诊|预约|出行|游览|逛|入住|退房|展[期览]|看展|观展|夜场|日场|航班|博物馆|美术馆|车次"
    r"|(?:可以?|能|要|先|再|就|不妨|早上|上午|中午|下午|晚上|[一二三四五六日天])去", re.IGNORECASE,
)
_CONTEXTUAL_ACTION = re.compile(
    r"\b(?:go|visit|fly|leave|depart|arrive|board|book|reserve|pay|purchase)\b"
    r"|前往|出发|返程|抵达|参观|就诊|预约|游览|入住|退房|(?:可以?|要|先|再|上午|下午|晚上)去", re.IGNORECASE,
)
_ACCESS_RULE = re.compile(
    r"\b(?:closed|open(?:s)? (?:on|at|from|until|daily|every)|is open|eligible|last (?:entry|admission))\b"
    r"|正常开放|照常开放|开放至|(?:周|星期|礼拜)[一二三四五六日天].{0,6}[开闭休][馆园]日|(?<!开)[闭休][馆园](?!日)"
    r"|(?<!未)开[馆园](?!日|闭)|开门|关门|歇业|营业至|停止入[场园馆境]|(?:最晚|最后)入[场园馆境]|\d{1,2}[:：]\d{2}\s*[止停]入",
    re.IGNORECASE,
)
_ACCESS = re.compile(
    r"\b(?:admission|entry|(?:get|let) in|tickets?|opening hours?|business hours?|eligibility|reservations?"
    r"|evening (?:entry|admission|session)|timed[- ]entry)\b"
    r"|开放|关闭|营业|入[场园馆境]|入座|检票|门票|车票|购票|买票|票价|预约|报[名考]资格|夜场|日场|指定日票?|通票",
    re.IGNORECASE,
)
OFFER_RATE = r"(?:\d+(?:\.\d+)?\s*%|[一二三四五六七八九十\d]+\s*折)"
_OFFER = re.compile(r"[一二三四五六七八九十\d]+\s*折|\d+\s*%\s*(?:off|discount)|\bdiscount\b|折扣|优惠", re.I)
_PRICE = re.compile(
    r"[$¥￥€£]\s*\d|\b(?:USD|CNY|RMB|EUR|GBP|HKD|JPY)\s*\d"
    r"|(?<!\w)\d[\d,.]*\s*(?:dollars?|euros?|pounds?)\b|\d\s*[万千百]?(?:元|块钱|美元|欧元)"
    r"|\b(?:free (?:entry|admission|shipping|of charge)|(?:is|are|it's|for) free|(?:pay|charge) for)\b"
    r"|免费|免票|免运费|多少钱",
    re.IGNORECASE,
)
_COST = re.compile(r"\b(?:fees?|pricing|prices?|costs?|how much)\b|收费|价[格目]|费[用率]|付款|预算", re.IGNORECASE)
_REFUND = re.compile(
    r"\b(?:refund\w*|(?:return|cancellation) polic(?:y|ies)|money back)\b"
    r"|退款|退费|退票|退订|退货政策", re.IGNORECASE,
)
_REQUEST = re.compile(
    r"[?？]|\b(?:plans?|itinerar(?:y|ies)|plann?ing|recommend\w*|compar\w*|when|whether"
    r"|can I|should I|do I need|what time|how much|verify|check|look up|official|which day)\b"
    r"|规划|计划|行程|安排|建议|推荐|查(?:一?下|询|证)|核实|确认|官方|何时|几点|什么时候|多少"
    r"|怎么|能否|是不是|是否|该不该|吗", re.IGNORECASE,
)
_TRAVEL = re.compile(r"\b(?:trip|travel|tour|vacation|holiday)\b|旅游|出游|旅行", re.IGNORECASE)
_TERM = re.compile(
    r"\d|\b(?:must|required|only|within|after|before|no|need|paid|buy|cannot|can|apply|denied|usually|typically)\b"
    r"|仅|限|前|须|需|得|要|应|可|能|截至|以[内外]|免|禁|已售|售罄|取消|恢复|拒绝|支付|通常|大多|多数|往往|极难|较难",
    re.IGNORECASE,
)
_FEE_CELL = re.compile(r"(?:free|complimentary|\d[\d,.]*(?:\s*[-–—至]\s*\d[\d,.]*)?)", re.IGNORECASE)
_DATE_LABEL = re.compile(
    r"(?:[^。！？；|｜·：:\n]{0,38}(?:出行日期|出发日期|出发|行程|日期|travel dates?|departure)\s*[·|｜：:\s]*)?"
    r"[\d\s年月日号周星期礼拜一二三四五六七八九十天返程出发抵达启程()（）/.,·–—至到-]+"
    r"(?:\s*[·|｜：:-]\s*[\u3400-\u9fffA-Za-z]{1,12}(?:出发|返程|抵达|启程))?", re.IGNORECASE,
)
_CLOSED_DAY_TOPIC = re.compile(r"[开闭休][馆园](?:日|规律|规则|情况|说明|坑|提醒|避坑)")
_SOURCE_SECTION = re.compile(r"来源|参考资料|核实来源|\bsources?\b|\breferences?\b", re.IGNORECASE)
_OPERATIVE_TERMS = re.compile(
    r"\b(?:must|required|only|cannot|paid|not allowed|deadline)\b|必须|仅限|需凭|须|不可|要先|免预约|截止",
    re.IGNORECASE,
)
_LOCAL_SOURCE_QUESTION = re.compile(
    r"\bwhat (?:does|did) (?:the|this|that) (?:original|file|document|judgment|asset|source) (?:say|specify)\b"
    r"|(?:原件|原文|文件|条文|准则)(?:里|中)?(?:怎么|如何)(?:说|写|规定)"
    r"|(?:复述|摘录|引用|转述)(?:这份|该)?(?:原件|原文|文件|条文|准则)",
    re.IGNORECASE,
)
_EXTERNAL_CHECK_REQUEST = re.compile(
    r"https?://|\b(?:look up|cross-check|verify|current(?:ly)?|latest|official (?:site|website)"
    r"|still (?:open|available|valid)|can I (?:go|visit|book|enter)|should I (?:go|book|pay))\b"
    r"|(?:查询|核实|查证|查一下|官网|官方公告|最新|目前|现在|今天|明天|能否(?:入场|退款|去)|是否仍)",
    re.IGNORECASE,
)


def decision_intent(text: str, *, has_read_judgment: bool = False) -> bool:
    """Recognize external rules and practical decisions that need current evidence."""
    if (has_read_judgment and _LOCAL_SOURCE_QUESTION.search(text)
            and not _EXTERNAL_CHECK_REQUEST.search(text)):
        return False
    return bool(_REFUND.search(text) or _REQUEST.search(text) and (
        _ACCESS_RULE.search(text) or _ACCESS.search(text) or _PRICE.search(text) or _COST.search(text) or _OFFER.search(text)
        or _TRAVEL.search(text)
        or _DATE.search(text) and _ACTION.search(text)
    ))


_BUDGET_HEADING = re.compile(
    r"\b(?:budget|estimate|estimated|range)\b|预算|预估|估算|参考区间|选区|住宿", re.IGNORECASE,
)
_PRICE_RANGE = re.compile(
    r"(?:[$¥￥€£]|USD|CNY|RMB)\s*\d[\d,.]*\s*[-–—至到~]\s*(?:[$¥￥€£]|USD|CNY|RMB)?\s*\d"
    r"|\d[\d,.]*\s*[-–—至到~]\s*\d[\d,.]*\s*(?:元|块钱|美元|欧元|dollars?|euros?|pounds?)",
    re.IGNORECASE,
)


_NUMERIC_PRICE = re.compile(
    r"[$¥￥€£]\s*\d|\b(?:USD|CNY|RMB|EUR|GBP|HKD|JPY)\s*\d"
    r"|(?<!\w)\d[\d,.]*\s*(?:dollars?|euros?|pounds?)\b|\d\s*[万千百]?(?:元|块钱|美元|欧元)",
    re.IGNORECASE,
)


def _needs_evidence(text: str, context: str = "", *, label: bool = False) -> bool:
    access = _ACCESS.search(text)
    if label or len(text) < 48 and text.endswith((":", "：")):
        fixed_label_price = bool(_NUMERIC_PRICE.search(text)
                                 and not _PRICE_RANGE.search(text) and not _BUDGET_HEADING.search(text))
        access_rule = bool(_ACCESS_RULE.search(text) and not _CLOSED_DAY_TOPIC.search(text))
        return bool(access_rule or _OFFER.search(text) or fixed_label_price
                    or access and _PRICE.search(text)
                    or _OPERATIVE_TERMS.search(text) and (access or _REFUND.search(text) or _COST.search(text)))
    access_context = bool(_ACCESS.search(context))
    rule_value = (
        (_FEE_CELL.fullmatch(text) or _DATE.fullmatch(text)) and (access_context or bool(_COST.search(context)))
        or access_context and bool(_CLOCK_TIME.search(text) or _DATE.search(text) and _DATE_LABEL.fullmatch(text))
    )
    if _DATE.search(text) and _DATE_LABEL.fullmatch(text):
        return bool(rule_value)
    return bool(
        _ACCESS_RULE.search(text) or _PRICE.search(text) or _OFFER.search(text)
        or _CLOCK_RANGE.search(text) and _RECURRING_HOURS.search(text)
        or _TERM.search(text) and (access or _COST.search(text) or _REFUND.search(text))
        or _DATE.search(text) and (access or _ACTION.search(text))
        or _CONTEXTUAL_ACTION.search(text) and _DATE.search(context)
        or rule_value
    )


@dataclass(frozen=True)
class DecisionBlock:
    id: str
    text: str
    start: int
    end: int
    requires_check: bool
    context: str = ""
    label: bool = False
    markdown_cell: bool = False
    fragment: bool = False
    column: str = ""
    row_label: bool = False


_HEADINGS = {f"h{level}" for level in range(1, 7)}
_BLOCK_TAGS = _HEADINGS | {
    "html", "body", "main", "article", "section", "aside", "header", "footer", "nav", "div", "p",
    "blockquote", "pre", "ol", "ul", "li", "dl", "dt", "dd", "table", "caption", "thead", "tbody",
    "tfoot", "tr", "td", "th", "figure", "figcaption", "details", "summary", "hr", "label",
}
_HIDDEN_TAGS = {"head", "script", "style", "template", "noscript", "svg"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


class _VisibleBlocks(HTMLParser):
    def __init__(self, source: str, prefix: str):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.prefix = prefix
        self.blocks: list[DecisionBlock] = []
        self.line_starts = [0, *(match.end() for match in re.finditer("\n", source))]
        self.start = 0
        self.parts: list[tuple[str, int, int]] = []
        self.inline: list[tuple[str, int]] = []
        self.flow_inline: tuple[tuple[str, int], ...] = ()
        self.bad_inline = False
        self.hidden_tag = ""
        self.hidden_depth = 0
        self.heading_tag = ""
        self.heading = ""
        self.table_header = False
        self.nav_depth = 0
        self.row_start: int | None = None
        self.column_labels: tuple[str, ...] = ()

    def _offset(self) -> int:
        line, column = self.getpos()
        return self.line_starts[line - 1] + column

    def _emit(self, value: str, start: int, end: int, context: str) -> None:
        content = re.sub(r"\s+", " ", value).strip()
        if content:
            raw = self.source[start:end]
            label = bool(self.heading_tag or self.table_header or self.nav_depth)
            source_citation = bool(not label and _SOURCE_SECTION.search(context)
                                   and re.search(r"""<a\b[^>]*\bhref\s*=\s*["']https?://""", raw, re.IGNORECASE))
            self.blocks.append(DecisionBlock(
                f"{self.prefix}{len(self.blocks) + 1}", content,
                start + len(raw) - len(raw.lstrip()), end - (len(raw) - len(raw.rstrip())),
                False if (self.nav_depth or source_citation) else _needs_evidence(content, context, label=label),
                context, label,
            ))

    def _boundary(self, start: int, end: int) -> None:
        if self.parts:
            runs: list[tuple[list[str], int, int]] = []
            for value, lo, hi in self.parts:
                if runs and runs[-1][2] == lo:
                    values, lo, _ = runs.pop()
                    values.append(value)
                else:
                    values = [value]
                runs.append((values, lo, hi))
            content = "".join(value for value, _, _ in self.parts)
            if len(runs) == 1:
                _, lo, hi = runs[0]
                self._emit(content, lo, hi, self.heading)
            elif not self.bad_inline and tuple(self.inline) == self.flow_inline:
                self._emit(content, self.start, start, self.heading)
            else:
                # A hidden element or block boundary can fall inside an inline
                # wrapper. Restrict these replacements to balanced text runs.
                summary = re.sub(r"\s+", " ", content).strip()[:160]
                surrounding = f"{self.heading}\n{summary}".strip()
                for values, lo, hi in runs:
                    self._emit("".join(values), lo, hi, surrounding)
            if self.heading_tag:
                self.heading = re.sub(r"\s+", " ", content).strip()[:160]
        self.parts.clear()
        self.start = end
        self.flow_inline = tuple(self.inline)
        self.bad_inline = False

    def _finish_row(self) -> None:
        if self.row_start is not None:
            row = self.blocks[self.row_start:]
            if len(row) > 1:
                if all(block.label for block in row):
                    self.column_labels = tuple(block.text[:100] for block in row)
                row_context = " | ".join(block.text[:120] for block in row)[:400]
                has_labels = len(self.column_labels) == len(row)
                for column, block in enumerate(row):
                    name = self.column_labels[column] if has_labels and not block.label else ""
                    context = "\n".join(part for part in (block.context, name, row_context) if part)
                    index = self.row_start + column
                    row_title = column == 0 and len(block.text) <= 24 and not re.search(r"\d", block.text)
                    self.blocks[index] = replace(
                        block, context=context, column=name, row_label=column == 0,
                        requires_check=_needs_evidence(block.text, context, label=block.label or row_title),
                    )
        self.row_start = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.hidden_depth:
            self.hidden_depth += tag == self.hidden_tag
            return
        start = self._offset()
        end = start + len(self.get_starttag_text())
        if tag in _HIDDEN_TAGS or any(name == "hidden" for name, _ in attrs):
            self._boundary(start, end)
            if tag not in _VOID_TAGS:
                self.hidden_tag, self.hidden_depth = tag, 1
        elif tag in _BLOCK_TAGS:
            self._boundary(start, end)
            if tag in _HEADINGS:
                self.heading_tag = tag
            elif tag == "table":
                self._finish_row()
                self.column_labels = ()
            elif tag == "tr":
                self._finish_row()
                self.row_start = len(self.blocks)
            elif tag in {"td", "th"}:
                self.table_header = tag == "th"
            elif tag == "nav":
                self.nav_depth += 1
        elif tag == "br":
            self.parts.append((" ", start, end))
        elif tag not in _VOID_TAGS:
            self.inline.append((tag, start))

    def handle_endtag(self, tag: str) -> None:
        start = self._offset()
        end = self.source.index(">", start) + 1
        if self.hidden_depth:
            if tag == self.hidden_tag:
                self.hidden_depth -= 1
                self.start = end
        elif tag in _BLOCK_TAGS:
            self._boundary(start, end)
            if tag == self.heading_tag:
                self.heading_tag = ""
            elif tag in {"td", "th", "tr"}:
                self.table_header = False
                if tag == "tr":
                    self._finish_row()
            elif tag == "nav" and self.nav_depth:
                self.nav_depth -= 1
            elif tag in {"thead", "tbody", "tfoot", "table"}:
                self.table_header = False
                self._finish_row()
                if tag == "table":
                    self.column_labels = ()
        elif tag not in _VOID_TAGS:
            if self.inline and self.inline[-1][0] == tag:
                self.inline.pop()
            else:
                self.bad_inline = True

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self.hidden_depth:
            inline_count = len(self.inline)
            self.handle_starttag(tag, attrs)
            if self.hidden_depth:
                self.hidden_depth = 0
            if len(self.inline) > inline_count:
                self.inline.pop()
            if tag == self.heading_tag:
                self.heading_tag = ""

    def handle_data(self, data: str) -> None:
        if not self.hidden_depth:
            pos = self._offset()
            self.parts.append((data, pos, pos + len(data)))

    def _entity(self, value: str) -> None:
        if not self.hidden_depth:
            pos = self._offset()
            end = pos + len(value)
            if self.source[end:end + 1] == ";":
                end += 1
            self.parts.append((unescape(self.source[pos:end]), pos, end))

    def handle_entityref(self, name: str) -> None:
        self._entity(f"&{name}")

    def handle_charref(self, name: str) -> None:
        self._entity(f"&#{name}")

    def close(self) -> None:
        super().close()
        self._boundary(len(self.source), len(self.source))
        self._finish_row()


_MARKDOWN_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_MARKDOWN_PREFIX = re.compile(r"[ \t]*(?:>[ \t]*)*(?:(?:#{1,6}|[-*+]|\d+[.)])[ \t]+)?(?:\[[ xX]\][ \t]+)?")
_MARKDOWN_HEADING = re.compile(r"#{1,6}[ \t]+$")
_TABLE_TOKEN = re.compile(r"\\.|(?P<pipe>\|)")
_TABLE_DIVIDER = re.compile(r":?-{3,}:?")
_OMIT_HTML_START = re.compile(r"<(p|li|h[1-6])(?:\s+[^<>]*)?>\s*\Z", re.IGNORECASE)
_SENTENCE_BOUNDARY = re.compile(r"(?<=[。！？；])\s*|(?<=[!?;])\s+(?=\S)|(?<=[a-z]{3}\.)\s+(?=[A-Z])")
_END_PUNCTUATION = re.compile(r"[。！？；.!?;]\Z")
_HANGING_CLAUSE = re.compile(r"[;；](?=\s*(?:</[a-z][a-z0-9-]*\s*>\s*)*\Z)", re.I)
_LINE_BREAK = re.compile(r"<br\b[^>]*>\s*", re.I)
_INLINE_MARKUP = re.compile(r"<(?P<close>/)?(?P<tag>[a-z][a-z0-9-]*)(?:\s+[^<>]*)?\s*/?>", re.I)
NUMBERED_OPTIONS = re.compile(r"[①-⑳]|\b(?:option|choice)\s+[A-Z\d]\b|(?:方案|选项)\s*[A-Za-z\d]", re.I)


def _inline_ranges(raw: str) -> list[tuple[int, int]] | None:
    """Find complete inline spans so a correction never cuts through a tag."""
    stack: list[tuple[str, int]] = []
    ranges: list[tuple[int, int]] = []
    if "<" in _INLINE_MARKUP.sub("", raw):
        return None
    for token in _INLINE_MARKUP.finditer(raw):
        tag = token["tag"].lower()
        if tag in _VOID_TAGS or token[0].endswith("/>"):
            if not stack:
                ranges.append((token.start(), token.end()))
        elif token["close"]:
            if not stack or stack[-1][0] != tag:
                return None
            _, left = stack.pop()
            if not stack:
                ranges.append((left, token.end()))
        else:
            stack.append((tag, token.start()))
    return None if stack else ranges


def _decision_fragments(text: str, blocks: list[DecisionBlock], *, html: bool) -> tuple[DecisionBlock, ...]:
    """Let independent clauses keep their own review outcome when the source is plain text."""
    pieces = []
    for block in blocks:
        raw = text[block.start:block.end]
        if (not block.requires_check or block.label or len(set(NUMBERED_OPTIONS.findall(block.text))) > 1
                or (not html and any(char in raw for char in "`*_[]<>"))):
            pieces.append(block)
            continue
        markup = _inline_ranges(raw) if html and "<" in raw else []
        if markup is None or (html and raw != unescape(raw)):
            pieces.append(block)
            continue
        boundaries = {0, len(raw)}
        boundaries.update(left for left, right in markup if _LINE_BREAK.fullmatch(raw[left:right]))
        boundaries.update(match.end() for match in _SENTENCE_BOUNDARY.finditer(raw)
                          if all(not left < match.end() < right for left, right in markup))
        ordered = sorted(boundaries)
        fragments = [(low, high, (_INLINE_MARKUP.sub("", raw[low:high]) if html else raw[low:high]).strip())
                     for low, high in zip(ordered, ordered[1:])]
        if len(fragments) <= 1 or any(not value for _, _, value in fragments):
            pieces.append(block)
            continue
        for index, (low, high, value) in enumerate(fragments, 1):
            span = raw[low:high]
            pieces.append(replace(block, id=f"{block.id}.{index}", text=re.sub(r"\s+", " ", value),
                                  start=block.start + low + len(span) - len(span.lstrip()),
                                  end=block.start + low + len(span.rstrip()),
                                  requires_check=_needs_evidence(value, block.context), fragment=True))
    return tuple(pieces)


def _markdown_cells(line: str) -> tuple[bool, list[tuple[int, int]]]:
    pipes = [match.start() for match in _TABLE_TOKEN.finditer(line) if match.lastgroup == "pipe"]
    if not pipes:
        return False, []
    leading, trailing = pipes[0] == 0, pipes[-1] == len(line) - 1
    ends = pipes[:]
    if not leading:
        ends.insert(0, -1)
    if not trailing:
        ends.append(len(line))
    return leading or trailing, [(left + 1, right) for left, right in zip(ends, ends[1:])]


def _table_delimiter(line: str, columns: int) -> bool:
    body = line[_MARKDOWN_PREFIX.match(line).end():].rstrip()
    _, cells = _markdown_cells(body)
    return len(cells) == columns and all(_TABLE_DIVIDER.fullmatch(body[a:b].strip()) for a, b in cells)


def collect_blocks(text: str, *, html: bool, prefix: str) -> tuple[DecisionBlock, ...]:
    """Return ordered, non-overlapping replacement ranges into this exact string."""
    if html:
        parser = _VisibleBlocks(text, prefix)
        try:
            parser.feed(text)
            parser.close()
        except (AssertionError, ValueError) as exc:
            raise ValueError("Could not read visible decision blocks") from exc
        return _decision_fragments(text, parser.blocks, html=True)
    blocks: list[DecisionBlock] = []
    offset = 0
    fence = ""
    heading = ""
    columns: tuple[str, ...] = ()
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        content = line.rstrip()
        marker = _MARKDOWN_FENCE.match(content)
        line_start = offset
        offset += len(line)
        if marker:
            if not fence:
                fence = marker[1]
                columns = ()
            elif marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        if marker or fence:
            continue
        start = _MARKDOWN_PREFIX.match(content).end()
        body = content[start:]
        if not body:
            columns = ()
            continue
        structural_heading = bool(_MARKDOWN_HEADING.search(content[:start]))
        framed, cells = _markdown_cells(body)
        cell_text = tuple(body[a:b].strip() for a, b in cells)
        divider = bool(cells and all(_TABLE_DIVIDER.fullmatch(value) for value in cell_text))
        if divider and (framed or columns):
            continue
        table_heading = bool(cells and not structural_heading and index + 1 < len(lines)
                             and _table_delimiter(lines[index + 1], len(cells)))
        if table_heading:
            columns = cell_text
        if not structural_heading and (framed or cells and len(columns) == len(cells)):
            row = " | ".join(value[:100] for value in cell_text)[:300]
            for column, ((lo, hi), value) in enumerate(zip(cells, cell_text)):
                if not value:
                    continue
                field = body[lo:hi]
                name = columns[column][:100] if column < len(columns) else ""
                context = "\n".join(part for part in (heading, name, row) if part)
                blocks.append(DecisionBlock(
                    f"{prefix}{len(blocks) + 1}", value,
                    line_start + start + lo + len(field) - len(field.lstrip()), line_start + start + lo + len(field.rstrip()),
                    _needs_evidence(value, context, label=table_heading), context, table_heading,
                    markdown_cell=True, column=name, row_label=column == 0,
                ))
            continue
        columns = ()
        blocks.append(DecisionBlock(
            f"{prefix}{len(blocks) + 1}", body, line_start + start, line_start + len(content),
            _needs_evidence(body, heading, label=structural_heading), heading, structural_heading,
        ))
        if structural_heading:
            heading = body[:160]
    return _decision_fragments(text, blocks, html=False)


def render_changes(text: str, blocks: tuple[DecisionBlock, ...], replacements: dict[str, str], *, html: bool) -> str:
    """Apply plain-text corrections or omit unchecked blocks, preserving surrounding structure."""
    if replacements.keys() - {block.id for block in blocks}:
        raise ValueError("Decision replacement refers to an unknown block")
    last_retained: dict[str, str] = {}
    trimmed: set[str] = set()
    for block in blocks:
        if block.fragment:
            group = block.id.rpartition(".")[0]
            if replacements.get(block.id) == "":
                trimmed.add(group)
            else:
                last_retained[group] = block.id
                trimmed.discard(group)
    terminal = {last_retained[group] for group in trimmed.intersection(last_retained)}
    sentence_end = {";": ".", "；": "。"}
    output: list[str] = []
    previous = 0
    for block in blocks:
        start, end = block.start, block.end
        raw = text[start:end]
        if block.id not in replacements:
            if block.id in terminal and (punctuation := _HANGING_CLAUSE.search(raw)):
                point = start + punctuation.start()
                output.extend((text[previous:point], sentence_end[punctuation[0]]))
                previous = point + 1
            continue
        if not previous <= start < end <= len(text):
            raise ValueError("Invalid decision block range")
        value = replacements[block.id].strip()
        if not value:
            if html:
                # Remove the wrapper only when this is its entire visible content.
                window = max(previous, start - 1_024)
                opening = _OMIT_HTML_START.search(text[window:start])
                closing = re.match(rf"\s*</{opening[1]}\s*>", text[end:], re.IGNORECASE) if opening else None
                if opening and closing:
                    start, end = window + opening.start(), end + closing.end()
            elif not block.markdown_cell and not block.fragment:
                start = max(previous, text.rfind("\n", 0, start) + 1)
                newline = text.find("\n", end)
                end = len(text) if newline == -1 else newline + 1
        elif block.fragment and (ending := _END_PUNCTUATION.search(block.text)) and not _END_PUNCTUATION.search(value):
            value += ending[0]
        if block.id in terminal and value.endswith((";", "；")):
            value = value[:-1] + sentence_end[value[-1]]
        if html:
            value = escape(value)
            if value and block.fragment and (line_break := _LINE_BREAK.match(raw)):
                value = line_break[0] + value
        elif value and len(value.splitlines()) != 1:
            raise ValueError("Decision replacement must fit the original line")
        elif block.markdown_cell:
            value = re.sub(r"[\\|]", lambda match: "\\" + match[0], value)
        output.extend((text[previous:start], value))
        previous = end
    return "".join((*output, text[previous:]))
