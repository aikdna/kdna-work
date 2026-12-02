"""What a delete says about being able to undo it — the honest half of the trash (G2 ②).

``recovery.py`` can make exactly one shape of delete recoverable (a single ``rm`` with literal
targets) and its own :data:`~coworker.recovery.SHELL_TRASH_COVERAGE` records that honestly. The
defect this module removes is not about coverage; it is about **silence**: the shape that *can* be
undone announced itself in the tool result ("moved … to the recovery trash (recoverable — not
erased)"), while every shape that cannot — a wildcard ``rm`` that erases thirty files, a chained
delete, ``find … -delete`` — ran through the ordinary path and returned ordinary success. A person
reading those two results side by side learns "deletes here can be put back" and is never given the
counterexample, at the one moment it matters. This is WF-21's class one layer down: the system
knows, the person is not told.

So every delete now says which it is, and when it cannot be undone, which of the four reasons
applies. Four deliberate properties:

The same fact is also put on the **approval card** for a bulk delete (:func:`card_clause`): that
is the one moment when "can this be put back?" can still change the person's answer, and the
permission check that builds the card has no working directory and never touches the store, so it
states the shape-only half — which can only get worse, never better.

* **Only a fact is added.** Nothing here decides whether a command runs, changes an approval,
  widens or narrows the batch-delete gate, or touches the trash; the permission engine and the
  shell path keep their behaviour exactly, and the recoverable path keeps its own (already
  honest) signal. This module only answers "what should the person be told about undoing this?".
* **Deterministic and model-free.** The answer comes from the command text and the recovery
  store's readiness — the same facts ``recovery.py`` already uses (:func:`delete_targets`,
  :func:`simple_rm_targets`) — never from anything the model said about the action.
* **The reason is stable and the sentence is actionable.** Five stable ids (``trashed``,
  ``recovery_disabled``, ``shape_not_covered``, ``erase_without_rm``,
  ``target_outside_working_directory``) each carry one sentence that names the cause, so a card,
  a transcript or an audit row can say *why* without inventing its own wording.
* **Silence only when there is no delete.** ``None`` means "this command does not delete
  anything"; a command that does delete always gets an answer, including the happy one.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

#: One sentence per reason. Kept as data so the shell result, the transcript and any future card
#: cannot drift into three different explanations of the same delete.
REASON_TEXT: dict[str, str] = {
    "trashed": "这次删除已移进回收站，可以从恢复面放回。",
    "recovery_disabled": "恢复功能当前是关闭的，所以这次删除无法放回。",
    "shape_not_covered": (
        "这次删除的目标无法静态确定（通配符／串联／管道／命令替换），产品只能把"
        "「一条 rm 加字面路径」的删除变成可放回，所以这一次不能放回。"
    ),
    "erase_without_rm": (
        "这次删除不是 rm 发出的（例如 find -delete、unlink，或程序自己擦除），"
        "产品无法把它变成可放回。"
    ),
    "target_outside_working_directory": (
        "删除目标不在命令自己的工作目录里，无法保证搬进回收站与执行器看到的是同一个位置，"
        "所以这一次不能放回。"
    ),
}


def _ready(recovery: Any) -> bool:
    return recovery is not None and bool(getattr(recovery, "enabled", False))


def _outside_working_directory(raw: str, cwd: str) -> bool:
    """True when ``raw`` resolves outside the command's own working directory.

    Mirrors the check the trash rewrite itself makes (``tools/shell.py::_recoverable_delete``)
    so the note and the behaviour cannot disagree about which paths are eligible.
    """
    base = Path(cwd).expanduser() if cwd else Path.cwd()
    try:
        root = base.resolve()
        candidate = Path(raw).expanduser()
        target = (root / candidate if not candidate.is_absolute() else candidate).resolve()
    except OSError:
        return False
    try:
        target.relative_to(root)
    except ValueError:
        return True
    return False


#: The clause the *approval card* appends, so a person weighing a bulk delete learns whether it
#: can be undone **before** they answer — the one moment when that fact can still change the
#: decision. Kept here, next to the classification it reports, so the card wording and the
#: result wording cannot disagree.
CARD_CLAUSE: dict[bool, str] = {
    # The positive case keeps its condition in the sentence: the shape is takeable, but the trash
    # rewrite also requires every target to sit inside the command's own working directory, and a
    # permission check has no cwd. Stating the good news without that caveat would be a claim this
    # layer cannot support; the result afterwards is what settles it.
    True: "；另外，这类删除可以移进回收站（前提是目标都在命令自己的工作目录内，否则不能放回）",
    False: "；另外，这次删除不能放回（目标形态不在回收站覆盖内）",
}


def shape_recoverable(command: str) -> Optional[bool]:
    """Shape-only answer for a decision point that has no cwd and no store in hand.

    ``None`` when the command deletes nothing. Otherwise whether the delete's *shape* is one the
    trash can take — the same question :func:`delete_recovery_note` answers, minus the two facts a
    permission check does not have (the command's working directory and whether the recovery layer
    is switched on). A ``False`` here can therefore only get worse, never better, which is why the
    card may state it as a fact.
    """
    from .recovery import delete_targets, simple_rm_targets

    if delete_targets(command) is None:
        return None
    return simple_rm_targets(command) is not None


def card_clause(command: str) -> str:
    """One clause for the approval card, or ``""`` when the command deletes nothing."""
    answer = shape_recoverable(command)
    return "" if answer is None else CARD_CLAUSE[answer]


def delete_recovery_note(
    command: str, *, cwd: str = "", recovery: Any = None
) -> Optional[dict[str, Any]]:
    """What to tell the person about undoing the delete ``command`` performs.

    ``None`` when the command deletes nothing. Otherwise a dict with ``recoverable`` (may this
    delete be put back), ``reason`` (one of :data:`REASON_TEXT`), ``text`` (the sentence), and the
    facts behind the verdict: ``count`` / ``unknown_count`` as ``recovery.delete_targets`` reported
    them, plus ``paths`` for the shapes whose targets are known.
    """
    from .recovery import delete_targets, simple_rm_targets

    targets = delete_targets(command)
    if targets is None:
        return None
    heads = set(targets.heads or ())
    paths: list[str] = []
    if not _ready(recovery):
        # The most actionable refusal first: the shape may be perfectly coverable, and turning the
        # feature back on is the fix. Saying "not covered" here would send the person to the wrong
        # conclusion.
        reason = "recovery_disabled"
    else:
        simple = simple_rm_targets(command)
        if simple is None:
            reason = "erase_without_rm" if "rm" not in heads else "shape_not_covered"
        elif any(_outside_working_directory(raw, cwd) for raw in simple):
            reason = "target_outside_working_directory"
            paths = list(simple)
        else:
            reason = "trashed"
            paths = list(simple)
    return {
        "recoverable": reason == "trashed",
        "reason": reason,
        "text": REASON_TEXT[reason],
        "count": int(targets.count),
        "unknown_count": bool(targets.unknown),
        "paths": paths,
    }
