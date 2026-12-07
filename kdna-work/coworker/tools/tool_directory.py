"""**工具目录（CodeMode 三规则）**——第 86 回合，2026-09-28。

**要解决的问题**（第 80 件普查）：**94 件工具全量进 prompt ＝ 15,111 token**，而我们所有记录只用到 7 条。
**Owner 的硬约束**：**一件工具都不许删** ⇒ 本模块**只改"何时装载"**：

  **(a) 目录按 token 预算内联，且每个命名空间永远可见** ——
      名称行（`<namespace>（N 件）：a, b, c…`）**永不进预算**：**预算为 0 时每个命名空间照样出现并带件数**。
  **(b) 完整签名按命名空间轮转选取** —— 预算内挑"给完整签名"的工具时**在命名空间之间轮转**，
      一个大的命名空间**不会饿死**别的（不是"按 token 从大到小塞满"）。
  **(c) 一个永远可调的搜索** —— 目录不完整时**主动广告**；`search_tools(query)` 返回
      **可直接用的工具名 ＋ 描述 ＋ 完整签名**（模型拿到就能调），并把它**装进本会话**
      （**第 88 回合改正口径**：装载寿命是"本会话、单调增长"，**不逐轮清空**——工具表在 provider
      那边属**前缀**，逐轮清空会让每个回合边界都变成一次全量 cache write；见 `engine.TurnEngine`）。

**为什么这样切**：`coworker/engine.py:50-59` 的缓存契约把 `registry.schemas()` 钉在 **STABLE PREFIX** 上
（`split_cache_prefix` 只放行 `<system-context>`）。注册表 schema/namespace 不变时，目录字节稳定；
合法工具池变更时，目录与其宣称的完整签名集合由同源重算更新；
而"搜索把签名带进来"会让前缀分叉 ⇒ 那笔代价**必须记在读数里**（第 85 件方案 §六）。

**不动的**：工具池（94 件一件不删）、权限、审批、红线、`validate_rule` 的红线。
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Sequence

# The gateway keeps its original frequent tools. CodeMode also sends the
# registered question and clock tools so a first request can use either directly.
GATEWAY_RESIDENT_TOOLS: tuple[str, ...] = ("run_shell", "write_file", "todo_write", "read_file", "list_files")
RESIDENT_TOOLS: tuple[str, ...] = (*GATEWAY_RESIDENT_TOOLS, "ask_user", "current_time")
#: 目录预算（第 184 件 R4：**由数据定**）：允许给"完整签名"的那部分 token 上限。名称行**不计入**（规则 a）。
DEFAULT_DIRECTORY_BUDGET_TOKENS = 1_000

#: High-precision detector for binary Office document deliverables (.docx/.xlsx/.pptx) so
#: lightweight models under `codemode`/`gateway` do not miss the deferred `office_document` tool.
#: Deliberately avoids bare English "word" (e.g. "500 word summary", "in other words").
_OFFICE_DOCUMENT_INTENT_RE = re.compile(
    r"(?:"
    r"\.(?:docx|xlsx|pptx)\b"
    r"|\b(?:docx|xlsx|pptx|powerpoint|excel|spreadsheet|workbook|ms\s*word|microsoft\s*word)\b"
    r"|\bword\s+(?:doc(?:ument)?|file|report|memo|contract|template)\b"
    r"|\b(?:create|generate|write|export|edit|update|revise|read|inspect|make|build)\s+(?:a\s+|an\s+|the\s+)?(?:ppt|slides?|deck)\b"
    r"|word\s*(?:文档|文件|报告|合同)"
    r"|excel\s*(?:表|表格|文件|工作簿)"
    r"|ppt\s*(?:文档|文件|演示|课件|幻灯片)"
    r"|电子表格|工作簿|演示文稿|幻灯片"
    r")",
    re.IGNORECASE,
)


def prompt_requests_office_document(text: str) -> bool:
    """Return True when user text clearly asks to read/create/edit a binary Office file."""
    return bool(text and _OFFICE_DOCUMENT_INTENT_RE.search(text))


def namespace_of(spec: Any) -> str:
    """这条工具的**命名空间**：取它**来源模块**的最后一段（`tools/shell.py` ⇒ `shell`；`agent.py` ⇒ `agent`）。

    不新造分类表：命名空间＝**我们本来就有**的模块边界（第 80 件那张家谱表用的也是它）。
    """

    module = str(getattr(getattr(spec, "func", None), "__module__", "") or "")
    parts = [p for p in module.split(".") if p]
    return parts[-1] if parts else "misc"


def group_by_namespace(specs: Sequence[Any]) -> dict[str, list[Any]]:
    groups: dict[str, list[Any]] = {}
    for spec in specs:
        groups.setdefault(namespace_of(spec), []).append(spec)
    for bucket in groups.values():
        bucket.sort(key=lambda s: s.name)
    return dict(sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])))


def schema_tokens(schema: dict, estimator=None) -> int:
    from ..compaction import estimate_tokens

    est = estimator or estimate_tokens
    return est([{"role": "assistant", "content": json.dumps(schema, ensure_ascii=False, sort_keys=True)}])


def choose_full_signatures(
    groups: dict[str, list[Any]], *, budget_tokens: int, resident: Iterable[str] = (),
    estimator=None,
) -> list[str]:
    """**(b) 按命名空间轮转**挑"给完整签名"的工具：一个命名空间一件、转着来，直到预算用完。

    常驻集**不占这份预算**（它们永远给完整签名）。返回**被选中给完整签名的工具名**。
    """

    chosen: list[str] = []
    spent = 0
    cursors = {ns: 0 for ns in groups}
    while True:
        progressed = False
        for ns in sorted(groups, key=lambda n: (-len(groups[n]), n)):  # 大命名空间先拿一轮，但**只拿一件**
            bucket = groups[ns]
            idx = cursors[ns]
            while idx < len(bucket) and bucket[idx].name in resident:
                idx += 1
            cursors[ns] = idx
            if idx >= len(bucket):
                continue
            spec = bucket[idx]
            cursors[ns] = idx + 1
            cost = schema_tokens(spec.schema, estimator)
            if spent + cost > budget_tokens:
                continue
            spent += cost
            chosen.append(spec.name)
            progressed = True
        if not progressed:
            break
    return chosen


def directory_text(
    specs: Sequence[Any],
    *,
    budget_tokens: int = DEFAULT_DIRECTORY_BUDGET_TOKENS,
    resident: Iterable[str] = RESIDENT_TOOLS,
    estimator=None,
) -> tuple[str, list[str]]:
    """生成**目录正文**（放进稳定前缀）⇒ `(文本, 给了完整签名的工具名)`。

    正文形状（逐字）：

        Tools (94 in 12 namespaces). Full signatures given to N; ask search_tools("…") for any other.
        Always loaded: run_shell, write_file, todo_write, read_file, list_files, ask_user, current_time
        shell (3): run_shell*, shell_task_output, shell_task_kill
        agent (24): ask_user, create_goal, …
        …
        （* = this turn has the full signature. Any namespace above is always listed — the name lines
          never consume the signature budget.）
    """

    registered = {spec.name for spec in specs}
    resident = tuple(name for name in resident if name in registered)
    resident_set = set(resident)
    groups = group_by_namespace(specs)
    chosen = choose_full_signatures(groups, budget_tokens=budget_tokens, resident=resident_set,
                                    estimator=estimator)
    chosen_set = set(chosen) | resident_set
    lines = [
        f"Tools ({len(specs)} in {len(groups)} namespaces). "
        f"Full signatures given to {len(chosen_set)}; call search_tools(\"…\") for any other — "
        f"the name list below is always complete (name lines never consume the signature budget).",
        "Always loaded: " + ", ".join(resident),
    ]
    for ns, bucket in groups.items():
        names = ", ".join(f"{s.name}{'*' if s.name in chosen_set else ''}" for s in bucket)
        lines.append(f"{ns} ({len(bucket)}): {names}")
    lines.append("* = this turn has the full signature; names without * are one search_tools call away.")
    if "office_document" in registered and "office_document" not in chosen_set:
        lines.append(
            "Office deliverables (.docx/.xlsx/.pptx): use office_document "
            "(call search_tools(\"office_document\") if its full schema is not loaded yet) "
            "instead of writing binary Office files with write_file."
        )
    return "\n".join(lines), chosen


def search_function(registry: Any, loaded: set[str]):
    """`search_tools` 的**那一个函数**（第 88 回合从 `directory_tools` 里提出，两处共用）。

    `loaded` 是**本会话已装载**的工具名集合（由引擎持有 ＝ `engine.TurnEngine._turn_tool_loads`）：
    搜索命中即写进去，引擎**下一次请求**就会带上它的完整签名。
    """

    def search_tools(query: str = "") -> dict:
        """Find tools by name or description. Returns each hit's exact name, one-line description
        and its FULL signature (JSON-schema) — the same shape the provider gets — so a hit is
        directly usable: call it by `name` with arguments matching `schema`.

        Args:
            query (str): Words to match against tool names and descriptions (empty = list all).
        """

        needle = str(query or "").strip().lower()
        # A query may name several tools or describe a capability in several
        # words. Treating the entire query as one substring made both invisible.
        query_names = set(re.findall(r"[\w]+", needle))
        exact_names = query_names.intersection(registry._tools)
        terms = set(re.findall(r"[^\W_]+", needle))
        hits = []
        for spec in registry._tools.values():  # noqa: SLF001 — 就是要遍历整池
            schema = spec.schema.get("function", {})
            haystack = f"{spec.name} {schema.get('description', '')}".lower()
            if exact_names:
                if spec.name not in exact_names:
                    continue
                score = 1
            elif len(terms) <= 1:
                # Preserve the existing one-word and empty-query behaviour.
                if needle and needle not in haystack:
                    continue
                score = 0
            elif needle:
                words = set(re.findall(r"[^\W_]+", haystack))
                score = len(terms.intersection(words))
                if needle in haystack:
                    score += len(terms) + 1
                if not score:
                    continue
            else:
                score = 0
            hits.append((score, {
                    "name": spec.name,
                    "namespace": namespace_of(spec),
                    "description": (str(schema.get("description") or "").splitlines() or [""])[0],
                    "schema": spec.schema,
                }))
        if len(terms) > 1 and not exact_names and hits:
            # Keep the best matching group, not every tool sharing a generic
            # word such as "file". Otherwise a natural query loads half the pool.
            best_score = max(score for score, _hit in hits)
            hits = [item for item in hits if item[0] == best_score]
        hits.sort(key=lambda item: -item[0])
        loaded.update(hit["name"] for _score, hit in hits)
        return {"ok": True, "query": query, "count": len(hits),
                "tools": [hit for _score, hit in hits]}

    return search_tools


def search_tool_spec(registry: Any, loaded: set[str]):
    """`search_tools` 的 **`ToolSpec`**（**可执行的那一份**）——第 88 回合。

    **为什么需要它**：`codemode` 档把 `search_tools` 写进**发给模型的那张表**，但**授权**（`_authorize`
    取 metadata）与**执行**（`_execute_bound_sync` → `registry.execute`）**两条路都只看 `registry`**
    ⇒ 模型一调就是 `unknown tool: search_tools`：**"声明了但没接线"**（与第 75／76／77 件同一形状）。

    **它刻意不进工具池**：池是**能力池**（94 件，一件不删），搜索是**装载机制**、不是一件能力
    ⇒ 放进池会让 `registry.schemas()` 从 94 变 95，也会在 `eager` 档改变今天那张表。
    """

    from .registry import ToolSpec, _schema_for

    built, _ = directory_tools(registry, loaded)
    if not built:
        # 搜索被关掉（或这一档不给搜索）⇒ **没有这一件**：调用方把它读成"未知工具"。
        return None
    wrapped = built[0]
    return ToolSpec(
        name="search_tools",
        schema=_schema_for(wrapped),
        func=wrapped,
        metadata=getattr(wrapped, "__aisuite_tool_metadata__", None),
    )


def directory_tools(registry: Any, loaded: set[str], *, budget_tokens: int = DEFAULT_DIRECTORY_BUDGET_TOKENS):
    """**(c) 永远可调的搜索**：`search_tools(query)` ⇒ 命中工具的**名字＋描述＋完整签名**，并装进本会话。"""

    from coworker.tools import schema as ai

    return [
        ai.tool(
            search_function(registry, loaded),
            metadata=ai.ToolMetadata(
                category="search",
                risk_level="low",
                capabilities=["search"],
                requires_approval=False,
            ),
        )
    ], []
