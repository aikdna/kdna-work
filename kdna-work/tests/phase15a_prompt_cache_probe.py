#!/usr/bin/env python3
"""阶段 15 修复单 A 的审计探针：把「每轮送给 provider 的消息布局」放到一个可复跑的、
**模型化**的前缀缓存下量一遍（改动前 / 改动后跑的是同一份探针、同一段会话）。

跑法（这是**脚本**不是 pytest 用例；默认 ``python_files`` 不匹配这个文件名）::

    cd kdna-work && ../.venv/bin/python tests/phase15a_prompt_cache_probe.py
    cd kdna-work && ../.venv/bin/python tests/phase15a_prompt_cache_probe.py --keep-tool-results
    cd kdna-work && ../.venv/bin/python tests/phase15a_prompt_cache_probe.py --rebuild
    cd kdna-work && ../.venv/bin/python tests/phase15a_prompt_cache_probe.py --volatile-prefix
    cd kdna-work && ../.venv/bin/python tests/phase15a_prompt_cache_probe.py --json
    # 量指定的一棵树（改动前/改动后对比必须用它，见下）
    ../.venv/bin/python tests/phase15a_prompt_cache_probe.py --tree /tmp/kdna-before --turns 10 --rounds 3

默认会话形态：10 轮 × 3 次工具往返（+ 每轮一次收尾回答）= 40 次请求；每次工具往返的
结果约 1.9k token（模拟一次真实文件读取）。跑完会自检"每个 turn 的请求数 == rounds+1"。

``--tree <path>``：在 import coworker **之前**把 ``<path>/kdna-work``（或 ``<path>`` 本身，
如果你直接指到 kdna-work 目录）插到 ``sys.path[0]``，导入后**硬守卫**断言
``coworker.__file__`` 正是那棵树里的 ``coworker/__init__.py``；不成立就**非零退出并说明
"实际导入的是 X"**，绝不在守卫失败时打印数字。这条守卫是必需的：本机 venv 里
``__editable__.coworker-0.0.0.pth`` + ``__editable___coworker_0_0_0_finder.install()`` 把
``coworker`` 硬指向当前仓，**只把脚本拷进旧树再跑会静默测到当前仓的代码**（2026-09-19 主指挥
复核实测：两棵树输出完全一致）。把脚本拷到旧树里跑时必须显式 ``--tree <那棵树>``。

被测对象是真的：真的 ``TurnEngine``、真的 ``ProviderRouter``、真的 ``coworker.usage``
账本与价格表折算。只有「provider」是桩 —— 它按前缀缓存语义记账：

  * 每次请求把消息数组切成一条确定性的 token 流；
  * ``cache_read`` = 这条流与**已缓存前缀**（此前每次请求的流）的最长公共前缀；
  * ``cache_write`` = 剩下的部分（Anthropic 形：cache breakpoint 打在请求末尾，
    于是新尾巴被写进缓存）；``input`` = 0。

诚实口径（也写进证据文档）:

  * tokenizer 是本文件里的确定性正则切分（本机没有真 tokenizer），所以 token 数是**模型化**
    的量，不是任何 provider 的真实计数；真命中率要真 key + 真额度，本探针**不碰**真 provider。
  * 价格表 ``_PRICE`` 是 Anthropic 形倍率（读 0.1x、写 1.25x）的**声明值**，不是任何厂商的真实
    报价；绝对金额只是量纲，前后对比的比例才是结论。
  * 状态目录是 ``mktemp``：``COWORKER_STATE_DIR`` / ``KDNWORK_USAGE_LEDGER`` /
    ``KDNWORK_USAGE_PRICING_FILE`` 都在 import coworker **之前**、且在 ``main()`` **之内**设好
    （本文件被 import 时对环境零副作用 —— 阶段 13 那次的教训）。
  * 不读凭据、不打凭据、不接触 Owner 的 ``~/.kdnawork`` 与任何 dev 实例。

阶段 15 修复单 D（每轮上下文块的体积）在同一个探针上加了两个**加法式**开关，默认行为不变
（不给开关时，本探针与 15-A 同形，``$0.2418`` / ``19.5%`` 仍可复现）：

* ``--real-context``：把那一百来 token 的**手写** ``_TURN_CONTEXT`` 换成**真** engine
  （``coworker.agent.build_engine`` + ``cowork_agent()``：真目录列表 provider、真技能菜单
  provider）在固定夹具下的真实产物。夹具 = 3 个根目录（primary scratch + 两个被授予的文件夹）
  + 12 个技能（描述 ~90 字符），会话形态仍是 10 轮 × 3 次工具往返；``--context-fixture big``
  换成 12 个根目录 + 40 个技能（预算负向对照用）。
* ``--context-attribution``：**同一段会话**再跑几遍反事实（把块整体去掉 / 去掉技能菜单 /
  只留一个根目录），用「有这块 vs 没这块」的 prompt 侧成本差给**贡献者**定价。这是归因，
  不是改法：它回答「这块值不值得动、先动谁」，每一行都是同一台探针、同一段会话、同一张价格表。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional, Sequence

# Anthropic 形声明费率（USD / 1M tokens）：读 0.1x、写 1.25x。不是任何厂商的真实报价。
_PRICE: dict[str, float] = {
    "input": 3.0,
    "output": 15.0,
    "cache_read": 0.30,
    "cache_write": 3.75,
}

#: 每轮都送给模型的「本轮上下文块」（真实形态：可用目录 + 技能菜单，几百字符）。
_TURN_CONTEXT = (
    "Available directories (you may use file/shell tools within these):\n"
    "- /tmp/phase15a/scratch [read-write] — primary scratch, the default place to save files\n"
    "- /tmp/phase15a/notes [read-only]\n"
    "Relative paths resolve against the primary directory; pass an absolute path to use "
    "another directory.\n\n"
    "Available skills — call load_skill(name) to load one's full instructions when it's "
    "relevant to the task:\n"
    "- note-reading: read and summarise notes\n"
    "- deck-writing: author a slide deck from notes\n"
)

_MODEL = "gpt-phase15a-fixture"

#: 确定性正则 tokenizer（不是任何 provider 的真 tokenizer，见文件头口径）。
_TOKEN_RE = re.compile(r"[A-Za-z0-9_./:@+-]+|[^\sA-Za-z0-9_]")

_TOOL_PAYLOAD = (
    "2026-Q3 planning notes. "
    + " ".join(
        f"item-{i:03d}: the note body line with a little structured detail and a reference."
        for i in range(150)
    )
)
_ANSWER = "Read the notes and summarised the three decisions that matter for this turn. " * 3


# --------------------------------------------------------------------------- #
# tokenizer + prefix-cache model
# --------------------------------------------------------------------------- #


def _content_text(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        out: list[str] = []
        for part in content:
            if isinstance(part, dict):
                if isinstance(part.get("text"), str):
                    out.append(part["text"])
                elif part.get("type") == "image_url":
                    out.append("<image>")
                elif part.get("type") == "file":
                    out.append("<file>")
            elif part is not None:
                out.append(str(part))
        return out
    return ["" if content is None else str(content)]


def tokens_of(messages: Sequence[dict[str, Any]]) -> list[str]:
    """消息数组 → 确定性 token 流（role/结构/内容都进流，顺序即字节顺序）。"""
    stream: list[str] = []
    for message in messages:
        stream.append(f"\x00{message.get('role')}")
        for piece in _content_text(message.get("content")):
            stream.extend(_TOKEN_RE.findall(piece))
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            stream.append(f"\x00call:{function.get('name')}")
            stream.extend(_TOKEN_RE.findall(str(function.get("arguments") or "")))
        if message.get("tool_call_id"):
            stream.append(f"\x00result-of:{message['tool_call_id']}")
    return stream


def lcp(left: Sequence[str], right: Sequence[str]) -> int:
    n = 0
    for a, b in zip(left, right):
        if a != b:
            break
        n += 1
    return n


class PrefixCache:
    """前缀缓存的最小模型：命中 = 与**已缓存前缀**的最长公共前缀长度。"""

    def __init__(self) -> None:
        self._cached: list[list[str]] = []

    def account(self, stream: list[str]) -> tuple[int, int]:
        read = max((lcp(stream, entry) for entry in self._cached), default=0)
        # The request's own breakpoint (end of request) is what the provider stores.
        self._cached.append(stream)
        return read, max(len(stream) - read, 0)


def reused_messages(previous: Sequence[dict[str, Any]], current: Sequence[dict[str, Any]]) -> int:
    """布局证据：current 开头有多少条消息与 previous **逐字节相同**（缓存能续上的边界）。"""
    n = 0
    while n < len(previous) and n < len(current) and previous[n] == current[n]:
        n += 1
    return n


def context_positions(messages: Sequence[dict[str, Any]]) -> list[int]:
    """本轮上下文块（``<system-context>``）落在哪些消息上。"""
    found: list[int] = []
    for index, message in enumerate(messages):
        for piece in _content_text(message.get("content")):
            if "<system-context>" in piece:
                found.append(index)
    return found


def content_tokens(message: dict[str, Any]) -> int:
    """The message's own content tokens (no role marker, no envelope) in the probe tokenizer."""
    return sum(len(_TOKEN_RE.findall(piece)) for piece in _content_text(message.get("content")))


def content_chars(message: dict[str, Any]) -> int:
    return sum(len(piece) for piece in _content_text(message.get("content")))


# --------------------------------------------------------------------------- #
# stub provider
# --------------------------------------------------------------------------- #


def _provider_classes() -> tuple[Any, Any, Any, Any]:
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
    from coworker.providers.base import TokenUsage

    class CacheStubProvider(ProviderClient):  # type: ignore[misc]
        """桩 provider：给出工具调用/最终回答，并按前缀缓存模型给出 usage。"""

        def __init__(self, cache: PrefixCache, *, rounds: int, after_call: Any = None) -> None:
            self.cache = cache
            self.rounds_per_turn = rounds
            self.rounds_left = 0
            self.turn = 0
            self.after_call = after_call
            self.requests: list[dict[str, Any]] = []
            self._previous: Optional[list[dict[str, Any]]] = None

        def capabilities(self, model: str) -> Any:
            return ModelCapabilities()

        def begin_turn(self, turn: int) -> None:
            self.turn = turn
            self.rounds_left = self.rounds_per_turn

        def complete(self, *, model: str, messages: list, tools=None, **settings: Any) -> Any:
            snapshot = json.loads(json.dumps(messages, default=str))
            stream = tokens_of(snapshot)
            read, write = self.cache.account(stream)
            positions = context_positions(snapshot)
            # The per-turn context block, measured as the payload it actually carries (no
            # role marker, no envelope): this is the size the 15-D budget talks about.
            block = snapshot[-1] if positions and positions[-1] == len(snapshot) - 1 else {}
            self.requests.append(
                {
                    "messages": snapshot,
                    "turn": self.turn,
                    "prompt_tokens": len(stream),
                    "cache_read": read,
                    "cache_write": write,
                    "reused_messages": (
                        0 if self._previous is None else reused_messages(self._previous, snapshot)
                    ),
                    "context_positions": positions,
                    "context_tokens": content_tokens(block),
                    "context_chars": content_chars(block),
                    "context_text": "\n".join(_content_text(block.get("content"))) if block else "",
                }
            )
            self._previous = snapshot
            if self.after_call is not None:
                self.after_call()
            if self.rounds_left > 0:
                self.rounds_left -= 1
                output = _TOOL_PAYLOAD
                turn = AssistantTurn(
                    tool_calls=[
                        ToolCall(
                            id=f"call_{len(self.requests)}",
                            name="read_notes",
                            arguments={"path": "notes.md"},
                        )
                    ],
                    finish_reason="tool_calls",
                )
            else:
                output = _ANSWER
                turn = AssistantTurn(text=_ANSWER, finish_reason="stop")
            turn.usage = TokenUsage(
                input=0,
                output=len(_TOKEN_RE.findall(output)),
                cache_read=read,
                cache_write=write,
            )
            return turn

    return CacheStubProvider, AssistantTurn, ModelCapabilities, ToolCall


# --------------------------------------------------------------------------- #
# session driver
# --------------------------------------------------------------------------- #


def _coworker_package_dir(tree: str) -> Path:
    """Where `coworker` must be importable from for `--tree <tree>`.

    Accepts either the checkout root (the directory that *contains* `kdna-work/`) or the
    `kdna-work` directory itself.
    """
    raw = Path(tree).expanduser().resolve()
    if (raw / "coworker" / "__init__.py").is_file():
        return raw
    return raw / "kdna-work"


def import_coworker(tree: Optional[str] = None) -> Path:
    """Import `coworker` from `tree` (when given) and HARD-GUARD what actually got imported.

    Why this guard exists: the venv's editable install (`__editable__.coworker-0.0.0.pth`,
    `__editable___coworker_0_0_0_finder.install()`) pins `coworker` to the current checkout.
    So copying this script into an extracted old tree and running it there measures *this*
    checkout while looking like an old-tree run — exactly the kind of "looks reproducible,
    actually measured something else" that evidence must not contain. The guard makes that
    failure loud and non-zero instead of silently printing numbers about the wrong tree.

    Returns the resolved `coworker/__init__.py` that was imported. Raises SystemExit(1) with
    an explicit message when `--tree` was given and a different tree got imported.
    """
    requested: Optional[Path] = None
    if tree:
        requested = _coworker_package_dir(tree)
        sys.path.insert(0, str(requested))

    import coworker  # noqa: PLC0415 — must come AFTER the sys.path fix, never at module level

    actual = Path(coworker.__file__).resolve()
    if requested is not None:
        expected = (requested / "coworker" / "__init__.py").resolve()
        if actual != expected:
            raise SystemExit(
                f"phase15a probe: 请求的树没有被导入，实际导入的是 {actual}\n"
                f"  --tree {tree}（解析为 {requested}）→ 期望 {expected}\n"
                "  （本机 venv 的 editable finder 把 coworker 钉在当前检出；只把脚本拷进旧树"
                "再跑会静默测到当前仓。）探针拒绝在守卫失败时打印任何数字。\n"
                "  修法：--tree 指向含 kdna-work/ 的检出根（或 kdna-work 目录本身），并确认"
                " <tree>/kdna-work/coworker/__init__.py 存在。"
            )
    return actual


def _git(workspace: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(workspace), *args], check=True, capture_output=True, text=True
    )


def make_git_workspace(root: Path) -> Path:
    ws = root / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    _git(ws, "init", "-q")
    _git(ws, "config", "user.email", "phase15a@example.invalid")
    _git(ws, "config", "user.name", "phase15a probe")
    (ws / "notes.md").write_text("seed\n", encoding="utf-8")
    _git(ws, "add", "-A")
    # `-c commit.gpgsign=false`: the probe must not depend on the operator's global git config.
    _git(ws, "-c", "commit.gpgsign=false", "commit", "-qm", "seed")
    return ws


def _churn(ws: Path, turn: int) -> None:
    """Make the workspace's git snapshot genuinely different for `turn`.

    A rebuild-per-turn shape only measures something if the snapshot the environment block
    renders actually changes: a new commit moves both the short log and the status line.
    """
    (ws / f"turn-{turn}.txt").write_text(f"turn {turn}\n", encoding="utf-8")
    _git(ws, "add", "-A")
    _git(ws, "-c", "commit.gpgsign=false", "commit", "-qm", f"churn {turn}")


def _engine_factory() -> Any:
    from coworker.engine import TurnEngine
    from coworker.permissions import PermissionEngine
    from coworker.tools import ToolRegistry

    def build(
        *,
        provider: Any,
        workspace: Path,
        instructions: Optional[str],
        messages: Optional[list],
        strip_tool_results: bool = True,
    ):
        registry = ToolRegistry()

        def read_notes(path: str) -> str:
            """Read one note file and return its text."""
            return _TOOL_PAYLOAD

        try:
            from coworker.tools.schema import ToolMetadata

            registry.register(
                read_notes,
                metadata=ToolMetadata(category="search", risk_level="low", requires_approval=False),
            )
        except Exception:  # pragma: no cover - aisuite missing means no tool registration
            registry.register(read_notes)
        engine = TurnEngine(
            provider=provider,
            registry=registry,
            permissions=PermissionEngine(workspace_root=workspace),
            model=_MODEL,
            instructions=instructions,
            max_iterations=8,
            messages=messages,
            context_provider=lambda: _TURN_CONTEXT,
        )
        # 本探针量的是「布局」，不是压缩策略。压缩边界变化、以及「已消费的工具结果清理」
        # （`strip_tool_results`，产品默认开）都会按设计改写 outbound 视图，各自有自己的
        # 取舍；`--keep-tool-results` 把后者关掉，用来把两个效应分开量。
        engine.compaction_settings = lambda: {
            "enabled": False,
            "strip_tool_results": strip_tool_results,
        }
        engine.audit_context = {
            "session_id": "phase15a",
            "agent": "probe",
            "workspace": str(workspace),
        }
        return engine

    return build


# --------------------------------------------------------------------------- #
# real-context fixture（阶段 15 修复单 D）
# --------------------------------------------------------------------------- #

#: 夹具的技能描述（~170 字符）刻意贴近真实安装里的写法：真实 SKILL.md 的 description
#: 通常把"做什么 + 什么时候用它"写在一句里，长度在 100–250 字符之间（本机自带的技能就是
#: 这个量级）。用短描述当夹具会把"截断"这条改动量成 0，那就是自己给自己挑了个轻夹具。
_REAL_SKILL_DESCRIPTION = (
    "Run the fixture's specialised job number {i}: it covers the inputs it expects, the steps "
    "it runs, and the exact conditions under which a session should prefer it over doing that "
    "work inline."
)

_CONTEXT_FIXTURES: dict[str, dict[str, int]] = {
    # 标准工作区：一个 primary scratch + 两个被授予的文件夹；12 个技能。
    "standard": {"roots": 3, "skills": 12},
    # 大工作区（预算负向对照）：12 个根目录 + 40 个技能。
    "big": {"roots": 12, "skills": 40},
}


def _seed_skills(state_dir: Path, count: int) -> Path:
    """Write `count` real SKILL.md folders into the session-global skills dir."""
    skills_dir = state_dir / "skills"
    # The attribution runs share one state dir: clear OUR fixtures first so the "no skill
    # menu" counterfactual really has an empty catalog (a variant that silently kept the
    # previous run's skills would understate the menu's cost).
    for stale in sorted(skills_dir.glob("probe-skill-*")) if skills_dir.is_dir() else []:
        shutil.rmtree(stale, ignore_errors=True)
    for index in range(count):
        folder = skills_dir / f"probe-skill-{index:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(
            "---\nname: probe-skill-{i:02d}\ndescription: {description}\n---\nBody.\n".format(
                i=index, description=_REAL_SKILL_DESCRIPTION.format(i=index)
            ),
            encoding="utf-8",
        )
    return skills_dir


def _fixture_roots(scratch: Path, workspace: Path, count: int) -> list[dict[str, Any]]:
    """`count` roots: the workspace is primary, the rest are folders granted to the session."""
    roots: list[dict[str, Any]] = [
        {"path": str(workspace), "writable": True, "label": "scratch"}
    ]
    for index in range(1, count):
        folder = scratch / f"granted-{index:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        roots.append(
            {"path": str(folder), "writable": index % 2 == 0, "label": folder.name}
        )
    return roots


def _real_engine_factory() -> Any:
    """Build the REAL engine (`build_engine` + `cowork_agent()`) — real context providers.

    The block this measures is therefore produced by the shipping code path, not by a
    hand-written string: `context_provider` is the same closure `build_engine` hands to the
    engine, and `roots` / the session-global skills dir are the only fixture inputs.
    """
    from coworker.agent import build_engine
    from coworker.agents import cowork_agent
    from coworker.permissions import Mode

    modes = {"interactive": Mode.INTERACTIVE, "plan": Mode.PLAN, "discuss": Mode.DISCUSS}

    def build(
        *,
        provider: Any,
        workspace: Path,
        roots: list[dict[str, Any]],
        messages: Optional[list],
        mode: str = "interactive",
        strip_tool_results: bool = True,
        with_context_block: bool = True,
        session_id: str = "phase15a",
    ):
        engine = build_engine(
            agent=cowork_agent(),
            workspace=workspace,
            provider=provider,
            roots=roots,
            mode=modes[mode],
            messages=messages,
            # The probe's ledger is keyed by this session id (the real engine otherwise records
            # under its own empty/None session and the totals below would read zero).
            session_id=session_id,
        )
        if not with_context_block:
            # Counterfactual only: the same engine/session with NO per-turn block at all.
            engine.context_provider = None
        # The scripted session reads one note per tool round; the real engine needs that tool
        # registered or the round would be an "unknown tool" error and the session shape (and
        # its ~1.9k-token tool result) would no longer match the stub-context run.
        def read_notes(path: str) -> str:
            """Read one note file and return its text."""
            return _TOOL_PAYLOAD

        try:
            from coworker.tools.schema import ToolMetadata

            engine.registry.register(
                read_notes,
                metadata=ToolMetadata(category="search", risk_level="low", requires_approval=False),
            )
        except Exception:  # pragma: no cover - aisuite missing means no metadata
            engine.registry.register(read_notes)
        engine.compaction_settings = lambda: {
            "enabled": False,
            "strip_tool_results": strip_tool_results,
        }
        return engine

    return build


async def _drive(engine: Any, text: str) -> int:
    events = 0
    async for _event in engine.run(text):
        events += 1
    return events


def run_session(
    *,
    mode: str,
    turns: int,
    rounds: int,
    state_dir: Path,
    workspace: Path,
    strip_tool_results: bool = True,
    context: Optional[dict[str, Any]] = None,
    session_id: str = "phase15a",
) -> dict[str, Any]:
    """Run the scripted session once.

    `context=None` → 15-A's hand-written `_TURN_CONTEXT` stub (the default; unchanged numbers).
    `context={...}` → the REAL engine for the given fixture variant:

        {"roots": 3, "skills": 12}                       # standard real-context run
        {"roots": 3, "skills": 12, "block": False}       # counterfactual: no block at all
        {"roots": 1, "skills": 12}                       # counterfactual: only the primary root
        {"roots": 3, "skills": 0}                        # counterfactual: no skill menu

    Counterfactuals exist to PRICE the contributors, not as proposed fixes.
    """
    from coworker import usage as usage_mod
    from coworker.providers.router import ProviderRouter

    CacheStubProvider, _assistant, _caps, _call = _provider_classes()
    build_engine = _real_engine_factory() if context is not None else _engine_factory()

    cache = PrefixCache()
    holder: dict[str, Any] = {}

    def volatile() -> None:
        """负向对照：每次请求都把「当前时间」重新递进一号（上游修之前的形态）。"""
        engine = holder.get("engine")
        if engine is None or "base_instructions" not in holder:
            return
        stamp = f"2026-09-19T10:{holder.get('n', 0):02d}:00Z"
        holder["n"] = holder.get("n", 0) + 1
        engine._current_instructions = (  # noqa: SLF001 - the probe models the pre-fix shape
            f"{holder['base_instructions']}\n\nCurrent time: {stamp}"
        )

    provider = CacheStubProvider(
        cache, rounds=rounds, after_call=(volatile if mode == "volatile-prefix" else None)
    )
    ledger = usage_mod.UsageLedger(
        state_dir / "usage" / "ledger.sqlite3",
        price_table=usage_mod.load_price_table(),
    )
    router = ProviderRouter(usage_ledger=ledger)
    router._clients["openai"] = provider  # noqa: SLF001 - the stub replaces the wire client

    def build(engine_messages: Optional[list]) -> Any:
        if context is None:
            first_instructions = _instructions_for(workspace)
            holder["base_instructions"] = first_instructions
            return build_engine(
                provider=router,
                workspace=workspace,
                instructions=first_instructions,
                messages=engine_messages,
                strip_tool_results=strip_tool_results,
            )
        _seed_skills(state_dir, int(context["skills"]))
        return build_engine(
            provider=router,
            workspace=workspace,
            roots=_fixture_roots(workspace.parent, workspace, int(context["roots"])),
            messages=engine_messages,
            mode=str(context.get("mode", "interactive")),
            strip_tool_results=strip_tool_results,
            with_context_block=bool(context.get("block", True)),
            session_id=session_id,
        )

    engine = build(None)
    holder["engine"] = engine

    async def session() -> None:
        # ONE event loop for the whole session: a per-turn `asyncio.run` tears the loop (and
        # its default executor) down between turns, which made the stream flaky and the turn
        # structure non-reproducible — the numbers below must be reproducible.
        for turn in range(1, turns + 1):
            if mode == "rebuild":
                _churn(workspace, turn)
                holder["engine"] = build(holder["engine"].messages)
            provider.begin_turn(turn)
            await _drive(holder["engine"], f"turn {turn}: read the notes and report back")

    try:
        with usage_mod.scope(session_id=session_id, purpose=usage_mod.PURPOSE_MAIN):
            asyncio.run(session())
    finally:
        # The real engine owns a shell executor; leave no process behind.
        executor = getattr(engine, "executor", None)
        if executor is not None and hasattr(executor, "close"):
            with contextlib.suppress(Exception):
                executor.close()

    rows = ledger.rows(session_id=session_id)
    totals = ledger.totals(session_id=session_id)
    # Self-check: the scripted session shape must be exactly what the numbers claim. A turn
    # that ran a different number of rounds means the measurement changed meaning.
    per_turn: dict[int, int] = {}
    for request in provider.requests:
        per_turn[request["turn"]] = per_turn.get(request["turn"], 0) + 1
    expected = {turn: rounds + 1 for turn in range(1, turns + 1)}
    assert per_turn == expected, f"unexpected turn structure: {per_turn} != {expected}"
    if context is not None and context.get("block", True):
        # What the engine actually sent as the block must be non-empty (a silently empty
        # block would make the numbers look great and mean nothing).
        assert any(request["context_tokens"] for request in provider.requests), (
            "real-context run sent no <system-context> block — the measurement would be vacuous"
        )
    return {"requests": provider.requests, "rows": rows, "totals": totals}


def _instructions_for(workspace: Path) -> str:
    """本棵树上真实的、会话开始时的系统提示（含 environment 块）。"""
    from coworker.environment import environment_context

    return "You are the probe agent.\n\n" + environment_context(workspace)


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #


def _cost(rows: Sequence[dict[str, Any]], *, input_price: float, output_price: float,
          read_price: float, write_price: float) -> dict[str, float]:
    prompt = sum(
        int(row.get("input_tokens") or 0)
        + int(row.get("cache_read_tokens") or 0)
        + int(row.get("cache_write_tokens") or 0)
        for row in rows
    )
    read = sum(int(row.get("cache_read_tokens") or 0) for row in rows)
    write = sum(int(row.get("cache_write_tokens") or 0) for row in rows)
    output = sum(int(row.get("output_tokens") or 0) for row in rows)
    modeled = (read * read_price + write * write_price + output * output_price) / 1_000_000
    no_cache = (prompt * input_price + output * output_price) / 1_000_000
    prompt_modeled = (read * read_price + write * write_price) / 1_000_000
    prompt_no_cache = prompt * input_price / 1_000_000
    return {
        "prompt_tokens": float(prompt),
        "cache_read_tokens": float(read),
        "cache_write_tokens": float(write),
        "output_tokens": float(output),
        "cache_read_share": (read / prompt) if prompt else 0.0,
        "cost_usd": modeled,
        "no_cache_cost_usd": no_cache,
        "prompt_cost_usd": prompt_modeled,
        "prompt_no_cache_cost_usd": prompt_no_cache,
        "prompt_saving_vs_no_cache": (
            (prompt_no_cache - prompt_modeled) / prompt_no_cache if prompt_no_cache else 0.0
        ),
    }


def report(
    result: dict[str, Any],
    *,
    mode: str,
    turns: int,
    rounds: int,
    strip_tool_results: bool = True,
) -> dict[str, Any]:
    import coworker

    requests = result["requests"]
    rows = result["rows"]
    totals = _cost(
        rows,
        input_price=_PRICE["input"],
        output_price=_PRICE["output"],
        read_price=_PRICE["cache_read"],
        write_price=_PRICE["cache_write"],
    )
    print("# phase15a prompt-cache layout audit（模型化：桩 provider + 前缀命中规则）")
    print(f"tree          : {Path(coworker.__file__).resolve().parent}")
    print(
        f"mode          : {mode}（turns={turns}, tool rounds/turn={rounds}, "
        f"strip_tool_results={strip_tool_results}）"
    )
    print("tokenizer     : in-file regex（确定性；不是 provider 真 tokenizer）")
    print(
        "price table   : in 3.00 / out 15.00 / cache_read 0.30 / cache_write 3.75 USD/Mtok"
        "（文件内声明值，非厂商报价）"
    )
    print()
    header = (
        f"{'req':>4} {'turn':>4} {'iter':>4} {'msgs':>5} {'prompt':>7} {'read':>7} "
        f"{'write':>7} {'read%':>6} {'reused_msgs':>12} {'ctx_at':>7}"
    )
    print(header)
    print("-" * len(header))
    per_turn_iters: dict[int, int] = {}
    for index, request in enumerate(requests, start=1):
        turn = int(request["turn"])
        per_turn_iters[turn] = per_turn_iters.get(turn, 0) + 1
        positions = request["context_positions"]
        ctx_at = "tail" if positions and positions[-1] == len(request["messages"]) - 1 else (
            f"#{positions[-1]}" if positions else "-"
        )
        share = (
            100.0 * request["cache_read"] / request["prompt_tokens"]
            if request["prompt_tokens"]
            else 0.0
        )
        print(
            f"{index:>4} {turn:>4} {per_turn_iters[turn]:>4} {len(request['messages']):>5} "
            f"{request['prompt_tokens']:>7} {request['cache_read']:>7} "
            f"{request['cache_write']:>7} {share:>5.1f}% "
            f"{request['reused_messages']:>12} {ctx_at:>7}"
        )
    print("-" * len(header))
    print(
        f"TOTAL requests={len(requests)} prompt={int(totals['prompt_tokens'])} "
        f"cache_read={int(totals['cache_read_tokens'])} "
        f"cache_write={int(totals['cache_write_tokens'])} "
        f"cache_read_share={totals['cache_read_share'] * 100:.1f}% "
        f"modeled_cost=${totals['cost_usd']:.4f} "
        f"no_cache_cost=${totals['no_cache_cost_usd']:.4f}"
    )
    print(
        f"PROMPT SIDE   : modeled=${totals['prompt_cost_usd']:.4f} vs no-cache "
        f"${totals['prompt_no_cache_cost_usd']:.4f} → "
        f"{totals['prompt_saving_vs_no_cache'] * 100:.1f}% below the no-cache upper bound "
        "（prompt 侧才是缓存能影响的量；output 两边一样）"
    )
    block_tokens = sum(int(request.get("context_tokens") or 0) for request in requests)
    block_chars = sum(int(request.get("context_chars") or 0) for request in requests)
    prompt_tokens = totals["prompt_tokens"] or 1.0
    print(
        f"CONTEXT BLOCK : payload_tokens={block_tokens} "
        f"（占 prompt token {100.0 * block_tokens / prompt_tokens:.1f}%）、"
        f"payload_chars={block_chars}、每条请求均 {block_tokens / max(len(requests), 1):.1f} token"
    )
    print(
        f"            : 该块每条请求都在缓存边界之后 → 它的 token 走 cache_write "
        f"${block_tokens * _PRICE['cache_write'] / 1_000_000:.4f}"
        "（上界口径；真实占比见 --context-attribution 的反事实差）"
    )
    print(f"ledger rows   : {len(result['rows'])}（全部走真 ProviderRouter + 真 usage 账本）")
    print(f"scratch       : {result.get('scratch', '') or '(见 --json 输出)'}")
    first_block = next(
        (request["context_text"] for request in requests if request.get("context_text")), ""
    )
    if first_block:
        print()
        print("--- 本轮上下文块逐字（第 1 次请求，真 provider 产物）---")
        print(first_block)
        print("--- /块 ---")
    payload = {
        "tree": str(Path(coworker.__file__).resolve().parent),
        "mode": mode,
        "turns": turns,
        "rounds": rounds,
        "strip_tool_results": strip_tool_results,
        "requests": len(requests),
        "context_block_tokens": block_tokens,
        "context_block_chars": block_chars,
        "price_usd_per_mtok": _PRICE,
        "totals": totals,
        "per_request": [
            {k: v for k, v in request.items() if k not in ("messages", "context_text")}
            for request in requests
        ],
    }
    return payload


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--turns", type=int, default=10, help="会话轮数（默认 10）")
    parser.add_argument("--rounds", type=int, default=3, help="每轮的工具迭代数（默认 3）")
    parser.add_argument(
        "--real-context",
        action="store_true",
        help=(
            "用真 engine（build_engine + cowork_agent）在固定夹具下的真目录列表 / 真技能菜单，"
            "替代 15-A 那个手写 _TURN_CONTEXT 桩块（阶段 15-D）。不给本开关 = 15-A 同形"
        ),
    )
    parser.add_argument(
        "--context-fixture",
        choices=sorted(_CONTEXT_FIXTURES),
        default="standard",
        help="--real-context 的夹具：standard = 3 根目录 + 12 技能；big = 12 根目录 + 40 技能",
    )
    parser.add_argument(
        "--context-attribution",
        action="store_true",
        help=(
            "只在 --real-context 下有意义的加法式表格：把同一段会话按反事实再跑几遍"
            "（去掉整块 / 去掉技能菜单 / 只留一个根目录），用 prompt 侧成本差给贡献者定价"
        ),
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="每轮重建引擎（模型化 resume / 定时任务 / 子运行的形态），并让工作区 git 状态每轮变化",
    )
    parser.add_argument(
        "--volatile-prefix",
        action="store_true",
        help="负向对照：把「当前时间」塞回稳定前缀（上游修之前的形态；只在桩块模式下有效）",
    )
    parser.add_argument(
        "--tree",
        default=None,
        help=(
            "要测量的树（含 kdna-work/ 的检出根，或 kdna-work 目录本身）。在 import coworker "
            "之前插到 sys.path[0]，导入后硬守卫：不是这棵树的 coworker 就非零退出、不打印数字"
        ),
    )
    parser.add_argument(
        "--keep-tool-results",
        action="store_true",
        help=(
            "关掉「已消费的工具结果清理」（产品默认开）。清理会改写 outbound 历史，"
            "把缓存命中截断在最新未被清的那一轮之前 —— 这是另一处已知取舍，"
            "打开本开关可以把它的效应从布局效应里分出来"
        ),
    )
    parser.add_argument("--json", action="store_true", help="额外打印机器可读 JSON")
    return parser.parse_args(list(argv) if argv is not None else None)


# --------------------------------------------------------------------------- #
# contributor attribution（阶段 15-D 第 1 步：这块值不值得动、先动谁）
# --------------------------------------------------------------------------- #


def attribution_table(
    *,
    turns: int,
    rounds: int,
    scratch: Path,
    state_dir: Path,
    workspace: Path,
    fixture: str,
    strip_tool_results: bool,
) -> dict[str, Any]:
    """Price every contributor by re-running THE SAME session as a counterfactual.

    Counterfactuals (this is attribution, not a fix — each one removes information the model
    would otherwise get):

    * ``no block at all`` — the same engine with no per-turn block: Δ = the block's whole cost;
    * ``no skill menu`` — empty session-global skills dir: Δ = the skill menu's cost;
    * ``primary root only`` — one root instead of N: Δ = the extra directory lines' cost;
    * ``plan mode`` — text-only size of the mode reminder (its cost delta is not attributable
      because the mode also changes what the stable prefix may contain).
    """
    base = dict(_CONTEXT_FIXTURES[fixture])
    variants: list[tuple[str, dict[str, Any]]] = [
        ("baseline (real block)", dict(base)),
        ("no block at all", {**base, "block": False}),
        ("no skill menu", {**base, "skills": 0}),
        ("primary root only", {**base, "roots": 1}),
        (
            "plan mode (reminder on)",
            {**base, "roots": 1, "skills": 0, "mode": "plan"},
        ),
    ]
    measured: dict[str, dict[str, Any]] = {}
    for name, spec in variants:
        key = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        result = run_session(
            mode="layout",
            turns=turns,
            rounds=rounds,
            state_dir=state_dir,
            workspace=workspace,
            strip_tool_results=strip_tool_results,
            context=spec,
            session_id=f"phase15a-{key}",
        )
        totals = _cost(
            result["rows"],
            input_price=_PRICE["input"],
            output_price=_PRICE["output"],
            read_price=_PRICE["cache_read"],
            write_price=_PRICE["cache_write"],
        )
        requests = result["requests"]
        measured[name] = {
            "spec": spec,
            "totals": totals,
            "block_tokens_per_request": (
                sum(int(r.get("context_tokens") or 0) for r in requests) / len(requests)
            ),
            "block_tokens": sum(int(r.get("context_tokens") or 0) for r in requests),
            "first_block": next(
                (r["context_text"] for r in requests if r.get("context_text")), ""
            ),
        }

    baseline = measured["baseline (real block)"]
    header = (
        f"{'variant':>26} {'blk tok/req':>12} {'prompt':>8} {'read%':>7} "
        f"{'write':>8} {'prompt-side $':>14} {'Δ vs baseline':>14}"
    )
    print()
    print("# 每轮上下文块 · 贡献者归因（同一段会话 × 反事实；模型化：桩 provider + 前缀命中规则）")
    print(f"fixture       : {fixture} {base}")
    print(header)
    print("-" * len(header))
    for name, _spec in variants:
        item = measured[name]
        totals = item["totals"]
        delta = totals["prompt_cost_usd"] - baseline["totals"]["prompt_cost_usd"]
        print(
            f"{name:>26} {item['block_tokens_per_request']:>12.1f} "
            f"{int(totals['prompt_tokens']):>8} {totals['cache_read_share'] * 100:>6.1f}% "
            f"{int(totals['cache_write_tokens']):>8} {totals['prompt_cost_usd']:>13.4f} "
            f"{delta:>+13.4f}"
        )
    print("-" * len(header))

    baseline_cost = baseline["totals"]["prompt_cost_usd"]
    block_delta = (
        baseline_cost - measured["no block at all"]["totals"]["prompt_cost_usd"]
    )
    skills_delta = baseline_cost - measured["no skill menu"]["totals"]["prompt_cost_usd"]
    roots_delta = (
        baseline_cost - measured["primary root only"]["totals"]["prompt_cost_usd"]
    )
    baseline_block_per_request = baseline["block_tokens_per_request"]
    print("ATTRIBUTION（反事实差 = 该贡献者在 prompt 侧的成本）")
    print(
        f"  whole per-turn block : Δ${block_delta:+.4f}  "
        f"（占 baseline prompt 侧 {100.0 * block_delta / baseline_cost:.1f}%；"
        f"块自身 {baseline_block_per_request:.1f} token/请求，"
        f"共 {baseline['block_tokens']} token / baseline prompt "
        f"{int(baseline['totals']['prompt_tokens'])} token）"
    )
    print(
        f"  skill menu           : Δ${skills_delta:+.4f}  "
        f"（占块的 {100.0 * skills_delta / block_delta if block_delta else 0.0:.1f}%）"
    )
    print(
        f"  directory lines      : Δ${roots_delta:+.4f}  "
        f"（占块的 {100.0 * roots_delta / block_delta if block_delta else 0.0:.1f}%；"
        f"只算了 baseline 多出来的那些目录行）"
    )
    plan_text = ""
    discuss_text = ""
    try:
        from coworker.agent import _DISCUSS_MODE_CONTEXT, _PLAN_MODE_CONTEXT

        plan_text = _PLAN_MODE_CONTEXT
        discuss_text = _DISCUSS_MODE_CONTEXT
    except Exception:  # pragma: no cover - the constants are module-level in the shipping tree
        pass
    plan_in_default = "Plan mode is active" in baseline["first_block"]
    plan_in_plan_mode = "Plan mode is active" in measured["plan mode (reminder on)"]["first_block"]
    print(
        f"  plan-mode reminder   : 文本 {len(_TOKEN_RE.findall(plan_text))} token"
        f"（discuss 文本 {len(_TOKEN_RE.findall(discuss_text))} token）；"
        f"interactive 会话里出现? {plan_in_default} / plan 会话里出现? {plan_in_plan_mode}"
    )
    print(
        "口径         : token 数是本文件的正则切分（模型化），金额是本文件声明的 Anthropic 形"
        "价格表；真 provider 的命中率与账单未测"
    )
    payload = {
        "fixture": fixture,
        "variants": {
            name: {
                "spec": item["spec"],
                "block_tokens": item["block_tokens"],
                "totals": item["totals"],
            }
            for name, item in measured.items()
        },
        "deltas_usd": {
            "whole_block": block_delta,
            "skill_menu": skills_delta,
            "directory_lines": roots_delta,
        },
        "block_tokens_per_request": baseline_block_per_request,
        "plan_reminder_tokens": len(_TOKEN_RE.findall(plan_text)),
        "plan_reminder_in_default_mode": plan_in_default,
        "plan_reminder_in_plan_mode": plan_in_plan_mode,
    }
    return payload


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    mode = "rebuild" if args.rebuild else ("volatile-prefix" if args.volatile_prefix else "layout")
    scratch = Path(tempfile.mkdtemp(prefix="kdna-phase15a-"))
    state_dir = scratch / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    price_file = scratch / "prices.json"
    price_file.write_text(json.dumps({"*": _PRICE}), encoding="utf-8")
    # 显式隔离：状态目录/账本/价格表全部落在 mktemp 里（不碰 ~/.kdnawork）。
    os.environ["COWORKER_STATE_DIR"] = str(state_dir)
    os.environ["KDNWORK_USAGE_LEDGER"] = str(state_dir / "usage" / "ledger.sqlite3")
    os.environ["KDNWORK_USAGE_PRICING_FILE"] = str(price_file)

    # FIRST import of coworker — guarded when `--tree` names the tree to measure. Nothing is
    # printed before this returns, so a guard failure can never be mistaken for a measurement.
    imported_from = import_coworker(args.tree)
    if args.tree:
        print(f"# tree guard OK: 请求的树 == 被导入的树（{imported_from}）")

    workspace = make_git_workspace(scratch)
    started = time.time()
    context = (
        dict(_CONTEXT_FIXTURES[args.context_fixture]) if args.real_context else None
    )
    result = run_session(
        mode=mode,
        turns=args.turns,
        rounds=args.rounds,
        state_dir=state_dir,
        workspace=workspace,
        strip_tool_results=not args.keep_tool_results,
        context=context,
    )
    result["scratch"] = str(scratch)
    payload = report(
        result,
        mode=mode,
        turns=args.turns,
        rounds=args.rounds,
        strip_tool_results=not args.keep_tool_results,
    )
    if args.context_attribution:
        if context is None:
            print()
            print("# --context-attribution 只在 --real-context 下有定义：桩块是一个字面量，"
                  "没有任何贡献者可以被拿掉。")
        else:
            attribution = attribution_table(
                turns=args.turns,
                rounds=args.rounds,
                scratch=scratch,
                state_dir=state_dir,
                workspace=workspace,
                fixture=args.context_fixture,
                strip_tool_results=not args.keep_tool_results,
            )
            payload["attribution"] = attribution
    payload["elapsed_s"] = round(time.time() - started, 2)
    payload["requested_tree"] = args.tree
    if args.json:
        print()
        print("JSON " + json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
