"""What the product surface can show and undo in the recovery store — the missing half.

``coworker/recovery.py`` can do everything the mechanism needs: it snapshots a file before a
change, moves a deleted file into the trash instead of erasing it, and can list and restore
both. But the **product surface** could only report counts and permanently empty the trash, so
"recoverable" was true of the bytes and false of the experience: there was nowhere to see *what*
had been set aside, and no way to put one file back. A defence that implies a capability the
product does not offer is worse than no defence (the plan's 不假装 invariant), and this module
is the smallest honest fix: a bounded, redacted view of the two sets, plus an undo for exactly
one named entry. It is the *product* half of the undo, not the whole human path — the desktop
Settings screen that would call it is a separate delivery, so a person still cannot click
"put it back" yet. Saying that here matters more than the code: the module must not be read as
evidence that the experience is finished (this is the same 不假装 rule one level up).

Three deliberate properties:

* **Bounded and leak-free.** At most :data:`MAX_SURFACE_ENTRIES` rows per set, newest first, and
  each row is reduced to what a person needs to recognise the file: the entry id, the workspace
  path it came from, its size, when, and why. The store's own ``dst`` (a path inside the state
  directory) is dropped — it is machine layout, not information, and the surface must not become
  a way to read the state dir out of the product.
* **Undo, not a second delete path.** ``restore_*`` puts one entry back where it came from. It
  never chooses a path of its own and never overwrites silently: an occupied original path is
  refused unless the caller explicitly asks for the overwrite, so "undo" cannot become a way to
  destroy whatever is there now.
* **Failures name themselves.** Every refusal carries a stable reason id plus one sentence a
  person can act on (the WF-21 lesson: "恢复失败" alone tells nobody which thing to fix).

This is a *host* surface. The model gets no tool for it: undo is a person's decision, and the
only recoverable-delete path the agent has is the shell's trash rewrite.
"""

from __future__ import annotations

from typing import Any

from .recovery import RecoveryError

#: How many rows each set reports. Both stores grow without bound by design (the trash is never
#: auto-pruned), so the surface must be bounded or the payload becomes the bigger problem than
#: the files: a person recognises what to put back from the newest few, and the counts above the
#: lists still say how much is there.
MAX_SURFACE_ENTRIES = 50

#: One sentence per refusal. Kept as data so the API, the tests and any future UI copy cannot
#: drift into three different explanations of the same failure.
RESTORE_REASON_TEXT: dict[str, str] = {
    "unknown_entry": "这个条目已经不在里面了——它可能已经被还原，或者回收站被清空过。",
    "target_exists": "原来的位置现在已经有同名内容了；确认覆盖之后再放回。",
    "payload_missing": "记录还在，但这条内容本身已经不在了，无法放回。",
    "store_disabled": "恢复功能当前是关闭的，所以这次改动没有留下可以放回的副本。",
    "restore_failed": "放回时出错了，原来的内容没有被改动。",
}


def _reason_id(exc: BaseException, *, target_exists: bool = False) -> str:
    """Map the store's exception onto one of the surface's own names."""
    text = str(exc)
    if "already exists" in text:
        return "target_exists"
    if "payload is gone" in text or "nothing to delete" in text:
        return "payload_missing"
    if "disabled" in text:
        return "store_disabled"
    if text.startswith("no ") or "no trash entry" in text or "no snapshot" in text:
        return "unknown_entry"
    return "target_exists" if target_exists else "restore_failed"


def _row(entry: dict[str, Any], *, kind: str) -> dict[str, Any]:
    """One bounded, redacted row. Never the store's own payload path."""
    return {
        "id": str(entry.get("id") or ""),
        "kind": kind,
        "path": str(entry.get("src") or ""),
        "bytes": int(entry.get("bytes") or 0),
        "at": float(entry.get("at") or 0),
        "reason": str(entry.get("reason") or ""),
        "is_dir": bool(entry.get("is_dir", False)),
        "run": str(entry.get("run") or ""),
    }


def surface(store: Any, *, limit: int = MAX_SURFACE_ENTRIES) -> dict[str, Any]:
    """The two sets a person can act on, newest first, bounded, plus what is hidden.

    ``truncated`` reports per set how many rows exist beyond the bound, so the UI can say
    "还有 N 条" instead of silently showing a partial list.
    """
    limit = max(1, int(limit))
    trash = list(store.list_trash())
    snapshots = list(store.list_snapshots())
    # Snapshots are appended oldest-first in the manifest; a person looks for the most recent.
    snapshots = sorted(snapshots, key=lambda row: float(row.get("at") or 0), reverse=True)
    return {
        "trash": [_row(row, kind="trash") for row in trash[:limit]],
        "snapshots": [_row(row, kind="snapshot") for row in snapshots[:limit]],
        "truncated": {
            "trash": max(0, len(trash) - limit),
            "snapshots": max(0, len(snapshots) - limit),
        },
        "note": (
            "快照是改动前自动留的副本（每轮每个文件一次）；回收站是删除时移进来的内容。"
            "放回一次只影响你选中的这一条。"
        ),
    }


def _refusal(entry_id: str, reason: str) -> dict[str, Any]:
    return {
        "ok": False,
        "id": str(entry_id),
        "reason": reason,
        "text": RESTORE_REASON_TEXT.get(reason, RESTORE_REASON_TEXT["restore_failed"]),
    }


def restore_trash(
    store: Any, entry_id: str, *, overwrite: bool = False
) -> dict[str, Any]:
    """Move one trashed entry back where it came from. Never overwrites unless asked."""
    entry_id = str(entry_id or "").strip()
    if not entry_id:
        return _refusal(entry_id, "unknown_entry")
    try:
        result = store.restore(entry_id, overwrite=bool(overwrite))
    except RecoveryError as exc:
        return _refusal(entry_id, _reason_id(exc))
    except Exception:  # noqa: BLE001 — a store fault is reported, never raised at the surface
        return _refusal(entry_id, "restore_failed")
    return {
        "ok": True,
        "id": entry_id,
        "restored": str(result.get("restored") or ""),
        "overwrote": bool(overwrite),
    }


def restore_snapshot(store: Any, snapshot_id: str) -> dict[str, Any]:
    """Put one pre-change snapshot back over its own path — the undo of a single change.

    Deliberately no ``overwrite`` switch: a snapshot's whole purpose is to replace the change
    that followed it, and asking a person to confirm that twice would train them to click
    through it. The path comes from the record, never from the caller.
    """
    snapshot_id = str(snapshot_id or "").strip()
    if not snapshot_id:
        return _refusal(snapshot_id, "unknown_entry")
    try:
        result = store.restore_snapshot(snapshot_id)
    except RecoveryError as exc:
        return _refusal(snapshot_id, _reason_id(exc))
    except Exception:  # noqa: BLE001
        return _refusal(snapshot_id, "restore_failed")
    return {"ok": True, "id": snapshot_id, "restored": str(result.get("restored") or "")}
