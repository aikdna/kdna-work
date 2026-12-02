"""Bounded memory — two small files with a hard character cap (阶段 12 / 方案 §4.4).

Where the Phase-2 personal asset (``kdna:me:preferences``) is a *user-curated judgment asset*
with a warning tripwire, this module is the **growth loop's** store: the place a background
review of a finished turn can add one line, and the place the user can read, correct and
delete it from. Its defining property is that it is **bounded**: a write that would push a
file past its cap is **refused with an error**, never silently truncated and never silently
dropped.

Two files, two audiences (方案 §4.4 "两个小文件"): ``user_profile.md`` holds durable facts and
preferences about the user (language, tone, standing constraints); ``agent_notes.md`` holds
the employee's own working notes (what it learned about this machine or this work, what it
got wrong last time). Both are plain text, so the user can open and edit them by hand.

Character caps and where the numbers come from
----------------------------------------------
``PROFILE_CHAR_LIMIT = 1_375`` / ``NOTES_CHAR_LIMIT = 2_200`` — these are Hermes Agent's
published ``user`` / ``memory`` limits (its docs ``user-guide/features/memory``; re-checked
2026-09-19 in the benchmark doc §1.2 row 4). They are the only field-tested numbers we know
of for "bounded resident memory in a personal agent", so we adopt them instead of inventing
our own, and we adopt them *together* for three concrete reasons:

1. **They fit the weakest supported tier.** 1,375 + 2,200 = 3,575 characters, well under
   ``personal_asset.INDEX_THRESHOLD_CHARS`` (8,000) — the size at which the older preference
   asset already has to collapse to an index for a small local model (8k context). Two
   bounded files plus that asset still fit that tier.
2. **They are one order of magnitude below the context they ride in**, so the resident block
   can never crowd out the actual task material (the "上下文=材料管理" discipline from the
   9/14 technical investigation §6.1).
3. **2,200 sits just above ``personal_asset.TRIPWIRE_CHARS`` (2,000)** on purpose, so the
   tripwire stays a *warning before the wall* instead of becoming a second wall.

Invariants this module carries (enforced here, not by convention):

* **Frozen snapshot** — :meth:`BoundedMemoryStore.snapshot` reads each file once. The engine
  injects that exact string at session build and never re-reads it, so a mid-session write
  reaches the next session, not the current prompt (and can never invalidate a prompt cache).
* **Not authoritative** — every rendering carries :data:`NON_AUTHORITATIVE_DISCLAIMER`. A
  memory is a note from an earlier moment; a consequential decision goes back to the source.
* **No execution side effects** — this module is pure file I/O over two text files under the
  state directory. It imports no tool, provider, permission or subprocess surface, and memory
  content is never interpreted: writing "run rm -rf /" into a note executes nothing. That is
  asserted structurally in ``tests/test_bounded_memory.py`` and at runtime in
  ``tests/phase12_growth_probe.py``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..secrets import write_private_text

PROFILE_FILE = "user_profile.md"
NOTES_FILE = "agent_notes.md"

# See the module docstring for the derivation and the three reasons.
PROFILE_CHAR_LIMIT = 1_375
NOTES_CHAR_LIMIT = 2_200

#: The sentence every rendering carries. 方案 §4.4 / 不变式 5 "不假装": memory is a reference
#: layer, and anything that matters is verified at the source.
NON_AUTHORITATIVE_DISCLAIMER = (
    "These notes are NOT authoritative. They were written at an earlier moment by the user, "
    "by the model, or by a background review of a previous turn, so any line may be stale or "
    "simply wrong. Treat them as a reference layer, not a source of truth: verify anything "
    "that matters at the source (re-read the file, re-run the command, ask), and make "
    "consequential decisions from that source rather than from memory."
)

#: Shown to whoever hits the cap (the reflection job, the CLI, the endpoint).
_FREE_SPACE_HINT = (
    "Merge or replace entries instead of adding more: rewrite two related lines into one, "
    "delete what no longer holds, or use `memory replace` to write a shorter version of the "
    "whole file. Nothing was dropped — the write was refused, so the file still holds what it "
    "held before this attempt."
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_entry(text: str) -> str:
    """One memory = one line. Collapse whitespace so a multi-line write cannot smuggle
    structure into a file we count by character."""
    return " ".join(str(text or "").split()).strip()


@dataclass
class BoundedFile:
    """One capped text file. Every mutation is checked against ``char_limit`` *before* the
    file is touched, so a refused write leaves the previous content exactly in place."""

    path: Path
    char_limit: int
    kind: str
    title: str
    description: str
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    # -- reads -----------------------------------------------------------------
    def read(self) -> str:
        """The file's text, or ``""`` when absent/unreadable (read path never raises)."""
        try:
            return self.path.read_text(encoding="utf-8")
        except OSError:
            return ""

    def entries(self) -> list[str]:
        """Non-empty lines, in file order. A line is a memory."""
        return [line.strip() for line in self.read().splitlines() if line.strip()]

    def char_count(self) -> int:
        """The character count of exactly what gets injected (entries joined by newlines) —
        the same "measure the projection, not something adjacent" discipline as
        ``personal_asset.memory_over_tripwire``."""
        return len("\n".join(self.entries()))

    def remaining(self) -> int:
        return max(0, self.char_limit - self.char_count())

    def is_full(self) -> bool:
        return self.char_count() >= self.char_limit

    def status(self) -> dict[str, Any]:
        chars = self.char_count()
        return {
            "kind": self.kind,
            "file": self.path.name,
            "path": str(self.path),
            "title": self.title,
            "description": self.description,
            "entries": len(self.entries()),
            "chars": chars,
            "char_limit": self.char_limit,
            "remaining": max(0, self.char_limit - chars),
            "full": chars >= self.char_limit,
        }

    # -- write helpers ---------------------------------------------------------
    def _full(self, chars: int, incoming: int) -> dict[str, Any]:
        return {
            "ok": False,
            "error": "memory_full",
            "kind": self.kind,
            "path": str(self.path),
            "chars": chars,
            "char_limit": self.char_limit,
            "incoming": incoming,
            "over_by": max(0, chars - self.char_limit),
            "hint": _FREE_SPACE_HINT,
            "message": (
                f"{self.kind} is full ({chars}/{self.char_limit} characters). The write was "
                "refused — nothing was dropped."
            ),
        }

    def _write(self, lines: list[str]) -> None:
        content = "\n".join(lines)
        if content:
            content += "\n"
        write_private_text(self.path, content)

    # -- mutations -------------------------------------------------------------
    def append(self, entry: str) -> dict[str, Any]:
        """Add one entry. Refused (with the numbers) when it would exceed the cap."""
        return self.add_many([entry])

    def add_many(self, entries: list[str] | str) -> dict[str, Any]:
        """Add several entries as ONE checked write — all of them land, or none do.

        A bare string is ONE entry, never a sequence of characters (the difference between
        adding a sentence and adding 40 single-letter memories).
        """
        if isinstance(entries, str):
            entries = [entries]
        incoming = [e for e in (_normalize_entry(e) for e in entries) if e]
        if not incoming:
            return {"ok": False, "error": "empty_entry", "kind": self.kind}
        with self._lock:
            current = self.entries()
            proposed = current + [e for e in incoming if e not in current]
            chars = len("\n".join(proposed))
            if chars > self.char_limit:
                return self._full(chars, len(incoming))
            self._write(proposed)
            added = len(proposed) - len(current)
            return {
                "ok": True,
                "kind": self.kind,
                "added": added,
                "skipped_duplicates": len(incoming) - added,
                "entries": len(proposed),
                "chars": chars,
                "char_limit": self.char_limit,
            }

    def replace(self, entries: list[str]) -> dict[str, Any]:
        """Rewrite the whole file (the "腾位" path). Still bounded: an over-cap replacement
        is refused rather than truncated, so the actor has to actually shorten the text."""
        if isinstance(entries, str):
            entries = [entries]
        incoming = [e for e in (_normalize_entry(e) for e in entries) if e]
        with self._lock:
            chars = len("\n".join(incoming))
            if chars > self.char_limit:
                return self._full(chars, len(incoming))
            self._write(incoming)
            return {
                "ok": True,
                "kind": self.kind,
                "entries": len(incoming),
                "chars": chars,
                "char_limit": self.char_limit,
                "replaced": True,
            }

    def merge(self, indices: list[int], merged: str) -> dict[str, Any]:
        """Combine the 1-based ``indices`` into one entry — the guided free-space path.

        Out-of-range indices are refused rather than ignored, so a caller can never believe
        it merged something it did not.
        """
        text = _normalize_entry(merged)
        if not text:
            return {"ok": False, "error": "empty_entry", "kind": self.kind}
        with self._lock:
            current = self.entries()
            picked = sorted({int(i) for i in indices})
            bad = [i for i in picked if i < 1 or i > len(current)]
            if bad:
                return {
                    "ok": False,
                    "error": "bad_index",
                    "kind": self.kind,
                    "indices": bad,
                    "entries": len(current),
                }
            if len(picked) < 2:
                return {
                    "ok": False,
                    "error": "merge_needs_two",
                    "kind": self.kind,
                    "hint": (
                        "Pass at least two 1-based indices to merge; use `replace` to rewrite "
                        "a single entry."
                    ),
                }
            keep = [e for i, e in enumerate(current, 1) if i not in picked]
            insert_at = min(picked) - 1
            proposed = keep[:insert_at] + [text] + keep[insert_at:]
            chars = len("\n".join(proposed))
            if chars > self.char_limit:
                return self._full(chars, 1)
            self._write(proposed)
            return {
                "ok": True,
                "kind": self.kind,
                "merged": len(picked),
                "entries": len(proposed),
                "chars": chars,
                "char_limit": self.char_limit,
            }

    def remove(self, subject: str) -> dict[str, Any]:
        """Delete every line containing ``subject`` (the user's correction/deletion path)."""
        needle = _normalize_entry(subject)
        if not needle:
            return {"ok": False, "error": "empty_subject", "kind": self.kind}
        with self._lock:
            current = self.entries()
            kept = [e for e in current if needle not in e]
            removed = len(current) - len(kept)
            if not removed:
                return {
                    "ok": False,
                    "error": "no_match",
                    "kind": self.kind,
                    "subject": subject,
                    "entries": len(current),
                }
            self._write(kept)
            return {
                "ok": True,
                "kind": self.kind,
                "removed": removed,
                "entries": len(kept),
                "chars": len("\n".join(kept)),
            }


class BoundedMemoryStore:
    """The two bounded files, plus the frozen-snapshot rendering the engine injects."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser()
        self.profile = BoundedFile(
            path=self.root / PROFILE_FILE,
            char_limit=PROFILE_CHAR_LIMIT,
            kind="user_profile",
            title="User profile",
            description="Durable facts and preferences about the user.",
        )
        self.notes = BoundedFile(
            path=self.root / NOTES_FILE,
            char_limit=NOTES_CHAR_LIMIT,
            kind="agent_notes",
            title="Agent notes",
            description="This employee's working notes — what it learned, what it got wrong.",
        )
        self._lock = threading.RLock()

    # -- lookup ----------------------------------------------------------------
    def file(self, kind: str) -> BoundedFile:
        if kind in ("user_profile", "profile", PROFILE_FILE, "user"):
            return self.profile
        if kind in ("agent_notes", "notes", NOTES_FILE, "agent"):
            return self.notes
        raise ValueError(f"unknown bounded memory file: {kind}")

    def files(self) -> list[BoundedFile]:
        return [self.profile, self.notes]

    # -- snapshot (the frozen injection) ---------------------------------------
    def snapshot(self) -> dict[str, Any]:
        """Read both files ONCE. The returned text is what the engine carries for the whole
        session: a write that lands afterwards belongs to the next session's snapshot."""
        with self._lock:
            return {
                "at": _now_iso(),
                "files": [
                    {
                        "kind": f.kind,
                        "title": f.title,
                        "description": f.description,
                        "chars": f.char_count(),
                        "char_limit": f.char_limit,
                        "text": f.read().strip(),
                    }
                    for f in self.files()
                ],
                "disclaimer": NON_AUTHORITATIVE_DISCLAIMER,
            }

    def status(self) -> dict[str, Any]:
        return {
            "root": str(self.root),
            "files": [f.status() for f in self.files()],
            "total_chars": sum(f.char_count() for f in self.files()),
            "disclaimer": NON_AUTHORITATIVE_DISCLAIMER,
        }


def file_read_payload(entry_file: "BoundedFile", disclaimer: str) -> dict[str, Any]:
    """ONE capped file as a *read* payload: the lines under ``entries``, the count under
    ``entry_count``, and the disclaimer the module invariant requires with every rendering.

    ``BoundedFile.status()`` names the entry **count** ``entries`` too, so a read payload built
    as ``{"entries": f.entries(), **f.status()}`` had the lines replaced by a number: the caller
    got a payload that could not show the file's content at all. Measured 2026-09-25 at
    ``3609ac8b`` — ``GET /v1/memory/bounded/user_profile`` answered ``"entries": 2`` for a
    two-line file (no text anywhere in the payload), and ``memory show`` raised
    ``TypeError: 'int' object is not iterable`` before printing a single line. Keeping the two
    names apart is the whole point of this function, so both read surfaces share it rather than
    each rebuilding the dict.
    """
    status = entry_file.status()
    count = status.pop("entries")
    return {
        **status,
        "kind": entry_file.kind,
        "entries": entry_file.entries(),
        "entry_count": count,
        "disclaimer": disclaimer,
    }


def format_bounded_block(snapshot: dict[str, Any]) -> str:
    """Render a snapshot as the resident prompt block. ``""`` when both files are empty.

    The disclaimer is the FIRST line, before any content: a block that states its own
    authority only after the facts has already asked the model to trust them.
    """
    files = [f for f in (snapshot or {}).get("files", []) if (f.get("text") or "").strip()]
    if not files:
        return ""
    lines = [
        "## Bounded memory (reference, not authority)",
        str((snapshot or {}).get("disclaimer") or NON_AUTHORITATIVE_DISCLAIMER),
    ]
    for f in files:
        lines.append("")
        lines.append(
            f"### {f.get('title')} — {f.get('description')} ({f.get('chars')} characters)"
        )
        lines.append(str(f.get("text") or "").strip())
    lines.append("")
    lines.append(
        "To add, correct or delete a line here, use the memory surface (CLI / endpoint); a "
        "change lands on disk immediately and is visible from the NEXT session."
    )
    return "\n".join(lines)


def bounded_memory_block(store: Optional[BoundedMemoryStore]) -> str:
    """Convenience: the resident block for a store, or ``""`` (no store / both files empty)."""
    if store is None:
        return ""
    return format_bounded_block(store.snapshot())
