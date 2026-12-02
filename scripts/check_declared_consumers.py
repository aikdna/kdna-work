#!/usr/bin/env python3
"""**"声明了但没消费者"的机器闸门**（第 77 回合，2026-09-28）。

**为什么有这条闸门**（同一形状**已经复发两次**）：

* 第 75 件查出：`HOOK_POINTS` 里"审批前/后"的名字**早在**（`coworker/hooks.py:60-61`），
  但 `coworker/` 里**一处 emit 都没有** ⇒ **"名字在"≠"会触发"**；
* 第 76 件查出：任务级 worktree（B8-B，`TaskRecord.isolation`）**能建**，
  但那条执行路径**从来没读过它** ⇒ **"隔离区建了"≠"模型在隔离区里跑"**。

**共同形状**：**一个能力被"声明/注册/构造"出来了，却没有任何消费者** ⇒ 它会**静默地什么都没做**。
⇒ 本闸门把这件事变成**每次运行都会查**的一条判据（人不必再发现第三次）。

**判据（窄，但真咬）**：

  R1 **hook 点名**：`HOOK_POINTS` 的每个名字，必须在 `coworker/`（**除 `hooks.py` 自己**）有**至少一处消费者**：
     ① 直接：`X.run("name", …)` / `X.run_async("name", …)`；**或**
     ② 经**接力函数**：字面量 `"name"` 作为实参传给**本文件里**一个"把点名的形参交给 run/run_async"的函数
        （第 75 件 `engine._emit_approval_hook`、第 68 件 `service._publish_state_change` 就是②）。
     两条都做不到 ⇒ **`DEAD_DECLARATION`（红）**——除非它在下面的**已知空转清单**里（那会**逐条点名**）。
  R2 **已知空转清单只许缩**：清单里的名字**一旦有了消费者** ⇒ **`STALE_IDLE_ENTRY`（红）**（该删就删，不许留着当挡箭牌）。
  R3 **面表（可扩展）**：每一条"声明面 → 它的消费点"各写一条**窄规则**（今天一条：`TaskRecord.isolation`
     必须在执行路径里被**读**——第 76 件那次接线的位置）。新增同类面＝往 `FACE_RULES` 加一行。

**⚠️ 它只保证"有消费者"，不保证"消费者是对的"**（`A-0-septies` 第 ③ 条）：
有消费者 ≠ 消费者接得对、也不 ≠ 行为正确（那是各自那件的负向与读数的事）。

**自带的负向对照（每次运行都跑）**：
  · **A**：把某一处的消费者删掉（注入）⇒ 必须红并**点名到那一处**；
  · **B**：**正常新增**一个声明面**并且同时加了消费者** ⇒ **不许误报**。

跑：`python3 scripts/check_declared_consumers.py`（`make lint` 与 `scripts/run_python_gates.py` 都会调它）。
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Iterable

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "kdna-work"))

COWORKER = REPO / "kdna-work" / "coworker"
#: 声明面自己的文件（不许拿它当消费者）。
HOOK_DECL_FILE = "coworker/hooks.py"
#: 认得出的"事件层调用"的接收者名字（窄口径：别把 `subprocess.run` 之类当 emit）。
EVENT_RECEIVERS = ("hook_registry", "registry", "_hook_registry", "_hooks", "hooks")

#: **已知空转清单**（"有声明、没消费者"，且**不打算补**——补 emit 属接线，要单独报批）。
#: 每一项都要有理由；**它只许缩**（R2）。
#:
#: 第 78 回合：回合开始/结束与压缩前后那**四项已接线**，按 R2 从清单里**删掉**（闸门当时正是
#: 这样红着提醒的）。剩下这两项**不是漏做**，是**今天真的没有那一个时刻**（理由逐字见下）。
#: 第 79 回合（Owner 裁定 A）：**这两项不立件**——理由照记："今天立一个没有消费者的点，就是在给
#: 这条闸门添一条新的空转项" ⇒ **不是"来不及"，是"没有真实消费者之前，不该声明"**。
#: 备注口径＝**设计上无单一时刻**（**不是待办**；**在第一个真实消费者出现前不开件**）；
#: **将来要接必须按"未来正确形状"接**（逐字在 `docs/w10.6-lifecycle-hooks-design.md` §11.5）。
KNOWN_IDLE: dict[str, str] = {
    "session_start": (
        "**设计上无单一时刻**（**不是待办**；**在第一个真实消费者出现前不开件**）："
        "会话是 `ConversationStore` 的记录，而引擎注册有**三处**插入点"
        "（`manager.get_engine` 的缓存插入、项目任务那条路、助手项目那条路）；挂在某一处 = 只覆盖一条路（假时刻）。"
        "**未来正确形状**＝先把那三处收敛到**唯一一个装载函数**，事件只在那一个函数里 emit（逐字见 "
        "docs/w10.6-lifecycle-hooks-design.md §11.5）"
    ),
    "session_end": (
        "**设计上无单一时刻**（**不是待办**；**在第一个真实消费者出现前不开件**）：收尾有**两条**不同语义"
        "（`delete_session` 删除＝真结束；`set_flags(archived=True)` 归档＝**可恢复、不是结束**）⇒ 不硬造一个二义的「结束」。"
        "**未来正确形状**＝拆成两个语义各自单一的事件 `session_archived`（可恢复）与 `session_deleted`（真结束）"
        "（逐字见 docs/w10.6-lifecycle-hooks-design.md §11.5）"
    ),
}

#: 声明面 → 消费点的**窄规则表**（今天一条；新增同类面＝加一行）。
#: 元组＝（面名, 文件, 函数名, 必须读到的**属性名**）。判据是 **AST 里的属性读取**（`x.<attr>`），
#: **不是文本包含**——本闸门第一版用文本包含，被自己的注入负向抓出破绽两次：
#: ① 变量名 `isolation_path` 里的同名词、② 文档串里的 `task.isolation` 都会让它误以为"还在读"。
#: ⇒ 现在要求函数体里**真的有一次属性读取**。
FACE_RULES: tuple[tuple[str, str, str, str], ...] = (
    (
        "TaskRecord.isolation",
        "coworker/server/manager.py",
        "_task_workspace",
        "isolation",
    ),
)


def py_files() -> dict[str, str]:
    return {
        str(path.relative_to(REPO / "kdna-work")): path.read_text(encoding="utf-8")
        for path in sorted(COWORKER.rglob("*.py"))
    }


def call_name(node: ast.Call) -> str:
    func = node.func
    return str(getattr(func, "attr", getattr(func, "id", "")) or "")


def receiver(node: ast.Call) -> str:
    """`a.b.run(...)` ⇒ `b`；`run(...)` ⇒ `""`。"""

    value = getattr(node.func, "value", None)
    if value is None:
        return ""
    return str(getattr(value, "attr", getattr(value, "id", "")) or "")


def is_event_call(node: ast.Call) -> bool:
    """是不是"在播事件"：`<事件接收者>.run/run_async(...)`。"""

    return call_name(node) in ("run", "run_async") and receiver(node) in EVENT_RECEIVERS


def relays_in(source: str) -> set[str]:
    """这个文件里的**接力函数**名：函数体里有 `<事件接收者>.run/run_async(<非字面量>)`。

    （第 75／68 件那两处就是接力：`_emit_approval_hook(hook_point, …)`／`_publish_state_change(hook_point, …)`。）
    """

    found: set[str] = set()
    try:
        tree = ast.parse(source)
    except SyntaxError:  # 语法坏掉由 py_compile 那条门负责，这里不重复报
        return found
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for inner in ast.walk(node):
            if (
                isinstance(inner, ast.Call)
                and is_event_call(inner)
                and inner.args
                and not isinstance(inner.args[0], ast.Constant)
            ):
                found.add(node.name)
                break
    return found


def consumers_of(names: Iterable[str], sources: dict[str, str]) -> dict[str, list[str]]:
    """逐个点名找消费者（直接调用或经接力函数）⇒ `{name: ["file:line (direct|relay:fn)", …]}`。"""

    wanted = set(names)
    hits: dict[str, list[str]] = {name: [] for name in wanted}
    for rel, text in sources.items():
        if rel == HOOK_DECL_FILE:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        relays = relays_in(text)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            callee = call_name(node)
            for arg in node.args:
                if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                    continue
                if arg.value not in wanted:
                    continue
                if is_event_call(node):
                    hits[arg.value].append(f"{rel}:{node.lineno} (direct)")
                elif callee in relays:
                    hits[arg.value].append(f"{rel}:{node.lineno} (relay:{callee})")
    return hits


def function_body(source: str, name: str) -> str | None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(source, node) or ""
    return None


def reads_declared_field(source: str, func: str, attr: str) -> bool | None:
    """这个函数里**真的读**了那一格吗？（`None` ＝ 找不到这个函数。）

    两种写法都算读：`x.<attr>`（`ast.Attribute`）与 `getattr(x, "<attr>", …)`（字面量第二实参）。
    **不数文本**：变量名里的同名词、文档串里的同名字符串**都不算**——本闸门第一版就是被这两样骗过。
    """

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    target = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func:
            target = node
            break
    if target is None:
        return None
    for inner in ast.walk(target):
        if isinstance(inner, ast.Attribute) and inner.attr == attr:
            return True
        if (
            isinstance(inner, ast.Call)
            and call_name(inner) == "getattr"
            and len(inner.args) >= 2
            and isinstance(inner.args[1], ast.Constant)
            and inner.args[1].value == attr
        ):
            return True
    return False


def check_face_rules(sources: dict[str, str]) -> list[str]:
    """R3：面表里每条"声明面 → 消费点"的窄规则（删掉消费点 ⇒ 直接红）。"""

    problems: list[str] = []
    for face, rel, func, attr in FACE_RULES:
        read = reads_declared_field(sources.get(rel, ""), func, attr)
        if read is None:
            problems.append(
                f"DEAD_DECLARATION: 面『{face}』没有消费者——{rel} 里找不到 `{func}`（接线的那一处）"
            )
        elif read is False:
            problems.append(
                f"DEAD_DECLARATION: 面『{face}』没有消费者——{rel}::{func} 里没有任何一处读 `.{attr}`"
            )
    return problems


def check(
    sources: dict[str, str],
    hook_points: Iterable[str],
    *,
    known_idle: dict[str, str] | None = None,
) -> tuple[list[str], dict[str, list[str]]]:
    """纯函数（可注入）⇒ `(问题清单, 每个点名的消费者)`。"""

    idle_list = KNOWN_IDLE if known_idle is None else known_idle
    hits = consumers_of(hook_points, sources)
    problems: list[str] = []
    for name, where in hits.items():
        if where:
            if name in idle_list:
                problems.append(
                    f"STALE_IDLE_ENTRY: {name} 已经有消费者了（{where[0]}）——"
                    "请把它从已知空转清单里删掉（清单只许缩）"
                )
            continue
        if name in idle_list:
            continue  # 已知空转：运行输出里**逐条点名**（不静默放过，但不算红）
        problems.append(
            f"DEAD_DECLARATION: hook 点名 {name} 没有任何消费者"
            "（`coworker/` 里找不到 run/run_async 调用，也没有接力函数接它）"
        )
    problems.extend(check_face_rules(sources))
    return problems, hits


def negative_controls(sources: dict[str, str], hook_points: Iterable[str]) -> tuple[list[str], str, str]:
    """**注入式负向**（每次运行都跑）：A 删一个消费者 ⇒ 必须红并点名；B 新增声明＋消费者 ⇒ 不许误报。

    返回 `(自身问题, A 的红的样子, B 的读数)`。
    """

    problems: list[str] = []
    red_shape = ""
    engine = "coworker/engine.py"
    original = sources.get(engine, "")

    # A · 把 `approval_request` 那一处消费者删掉（注入到**内存里的副本**，不动磁盘）
    if '"approval_request"' not in original:
        problems.append(
            'DECLARED_CONSUMERS_SELF_TEST_A: 注入夹具不成立——coworker/engine.py 里找不到 "approval_request"'
        )
    else:
        injected = dict(sources)
        injected[engine] = original.replace('"approval_request"', '"approval_request_BROKEN"')
        reds, _hits = check(injected, hook_points)
        named = [p for p in reds if p.startswith("DEAD_DECLARATION") and "approval_request" in p]
        if not named:
            problems.append(
                "DECLARED_CONSUMERS_SELF_TEST_A: 把 `approval_request` 的消费者删掉竟然没红"
            )
        else:
            red_shape = named[0]

    # B · 正常新增一个声明面 ＋ 同时加一个消费者 ⇒ 不许误报
    fresh = dict(sources)
    # 用**认得出的接收者名**（`EVENT_RECEIVERS` 里那几个）——这正是本闸门的口径：
    # 换一个不认识的接收者名 ⇒ 会被当"没消费者"（假红，逼你要么改名要么把名字加进那张表）。
    fresh["coworker/_w77_probe.py"] = (
        'def fire(registry):\n    registry.run_async("w77_brand_new_point", {})\n'
    )
    reds, hits = check(fresh, [*hook_points, "w77_brand_new_point"])
    if any("w77_brand_new_point" in p for p in reds):
        problems.append("DECLARED_CONSUMERS_SELF_TEST_B: 新声明面＋消费者被误报成空转")
    fresh_reading = f"w77_brand_new_point ← {hits['w77_brand_new_point'][0]}"
    return problems, red_shape, fresh_reading


def directory_promise_problems(*, cut_the_wiring: bool = False) -> list[str]:
    """**R4（第 106 回合）**：**凡写进提示／目录的承诺，必须有消费者（必须为真）**。

    本条的实例：`codemode` 档的目录在头部写 `Full signatures given to 13` 并给 13 个名字打 `*`
    （含义逐字＝"this turn has the full signature"）—— 那么**这 13 个名字必须真的出现在
    `outbound_tools()` 里**。第 106 件之前**它们是空转的**（表里只有 6 件）⇒ **模型读到的是假称**。

    `cut_the_wiring=True` ＝ **负向**：把 `_directory_chosen` 掐掉 ⇒ **这条必须红**（证明它在咬）。
    """

    import re
    import tempfile

    from coworker.agent import tool_directory_parts
    from coworker.server.manager import SessionManager

    tmp = Path(tempfile.mkdtemp(prefix="w106-gate-"))
    ws = tmp / "ws"
    ws.mkdir(parents=True)
    manager = SessionManager(workspace=ws, data_dir=tmp / ".coworker")
    engine = manager.get_engine("gate", agent="cowork", workspace=str(ws))
    engine.tool_loading = "codemode"
    # Complete legitimate registry/catalog refresh before the negative disconnect.
    engine.outbound_tools()
    text, chosen = tool_directory_parts(engine.registry)
    engine._directory_chosen = () if cut_the_wiring else tuple(chosen)

    starred = {m for m in re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\*", text)}
    table = {str((s.get("function") or {}).get("name") or "") for s in (engine.outbound_tools() or [])}
    missing = sorted(starred - table)
    if not missing:
        return []
    return [
        "FALSE_PROMISE: 目录/提示里宣称给了完整签名的名字没出现在 outbound_tools() 里 → "
        + ", ".join(missing)
    ]


def main() -> int:
    from coworker.hooks import HOOK_POINTS

    sources = py_files()
    problems, hits = check(sources, HOOK_POINTS)
    # **R4（第 106 回合）**：目录/提示里的**承诺必须为真**（写进提示的名字必须在发出去的表里）。
    try:
        promise_problems = directory_promise_problems()
        promise_negative = directory_promise_problems(cut_the_wiring=True)
    except Exception as exc:  # noqa: BLE001 — 跑不起来要显式红，不许静默放过
        promise_problems = [f"FALSE_PROMISE: R4 检查跑不起来：{type(exc).__name__}: {exc}"]
        promise_negative = []
    problems.extend(promise_problems)
    if not any(p.startswith("FALSE_PROMISE") for p in promise_negative):
        problems.append("FALSE_PROMISE_SELF_TEST: 掐掉接线竟然没红（R4 这条闸没在咬）")
    own, red_shape, fresh_reading = negative_controls(sources, HOOK_POINTS)
    problems.extend(own)

    wired = sum(1 for where in hits.values() if where)
    print(
        f"声明面消费者闸门：hook 点名 {len(HOOK_POINTS)} 个（有消费者 {wired} / 已知空转 {len(KNOWN_IDLE)}）"
        f" ＋ 面表 {len(FACE_RULES)} 条 · 红的 {len(problems)}"
    )
    for name, where in sorted(hits.items()):
        if where:
            print(f"  ✓ {name:20s} ← {where[0]}")
    print("  已知空转清单（**逐条点名**；有声明没消费者，本件不补）：")
    for name in sorted(KNOWN_IDLE):
        print(f"  ⚠️ {name:20s} {KNOWN_IDLE[name]}")
    if problems:
        print("\n".join(problems))
        return 1
    print("✓ R1 每个 hook 点名都有消费者（直接或经接力函数）／✓ R2 空转清单没有过期项／✓ R3 面表在执行路径上")
    print("✓ R4 目录/提示里宣称的完整签名**真的发得出去**（第 106 回合；负向＝掐掉接线必红）")
    print(f"✓ 负向 A（删掉一处消费者 ⇒ 必红并点名）：{red_shape}")
    print(f"✓ 负向 B（新增声明＋消费者 ⇒ 不误报）：{fresh_reading}")
    print('⚠️ 本闸门**只保证"有消费者"，不保证"消费者是对的"**（接得对不对是各自那件的事）')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
