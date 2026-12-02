"""WG-10 correction guard — the Tailwind content globs must not depend on the process cwd.

Root cause of the WG-10 misdiagnosis: `content: ["./index.html", "./src/**/*.{ts,tsx}"]` is
resolved by Tailwind against the **process cwd**. When the tooling runs from another directory (the
acceptance harness starts children with cwd = repo root), Tailwind matched no source file and
emitted **no utility layer**: `.flex`, `.gap-3`, `.rounded-tokcard`, `.bg-panel` were all absent
from the served CSS, so the Skills page looked unstyled while the built bundle — same config, cwd =
the GUI directory — was correct.

RED on the old config: the entries below are relative, so the first assertion fails. The check runs
the real config through node (no regex parsing of the file), so a future edit that reintroduces a
cwd-dependent glob goes red here rather than in someone's eyes.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

GUI = Path(__file__).resolve().parents[1] / "surfaces" / "gui"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to read the ESM config")
def test_content_globs_are_absolute_and_resolve_inside_the_gui_directory():
    script = (
        "import cfg from '" + str(GUI / "tailwind.config.js") + "';"
        "console.log(JSON.stringify(cfg.content));"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True, text=True, timeout=60, cwd=str(GUI),
    )
    assert proc.returncode == 0, proc.stderr[-400:]
    entries = json.loads(proc.stdout.strip().splitlines()[-1])
    assert entries, "the config must declare where the class names live"
    for entry in entries:
        assert Path(entry).is_absolute(), (
            f"content glob {entry!r} is cwd-relative: Tailwind resolves it against the process cwd, "
            f"so running the tooling from another directory silently emits no utilities (WG-10)"
        )
        # The non-glob part must be a real path inside the GUI directory.
        base = Path(entry.split("*", 1)[0].rstrip("/") or entry)
        assert str(base).startswith(str(GUI)), f"{entry!r} points outside the GUI directory"
        assert base.exists(), f"{entry!r} does not resolve to anything on disk"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to read the ESM config")
def test_the_config_reads_the_same_from_any_working_directory(tmp_path):
    """The whole point: the value must not change with the caller's cwd."""
    script = (
        "import cfg from '" + str(GUI / "tailwind.config.js") + "';"
        "console.log(JSON.stringify(cfg.content));"
    )
    outputs = []
    for cwd in (str(GUI), str(tmp_path)):
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            capture_output=True, text=True, timeout=60, cwd=cwd,
        )
        assert proc.returncode == 0, proc.stderr[-400:]
        outputs.append(proc.stdout.strip().splitlines()[-1])
    assert outputs[0] == outputs[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to read the ESM config")
def test_postcss_pins_the_tailwind_config_path():
    """The other half of the same cwd bug.

    Tailwind's PostCSS plugin looks for `tailwind.config.js` relative to **`process.cwd()`**; with
    no config it falls back to defaults and emits base resets only — no utility classes at all
    (measured: 11,473 bytes vs 62,191 bytes for the same `/src/tailwind.css`). The acceptance
    harness starts children with cwd = repo root, so the plugin must be told where the config is
    rather than left to guess. RED on the old config: the plugin entry carried no `config` path.
    """
    script = (
        "import cfg from '" + str(GUI / "postcss.config.js") + "';"
        "const t = cfg.plugins.tailwindcss;"
        "console.log(JSON.stringify(typeof t === 'object' ? (t.config || null) : null));"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True, text=True, timeout=60, cwd=str(GUI),
    )
    assert proc.returncode == 0, proc.stderr[-400:]
    pinned = json.loads(proc.stdout.strip().splitlines()[-1])
    assert pinned, "the tailwindcss plugin must be given an explicit `config:` path (WG-10)"
    assert Path(pinned).is_absolute(), "the pinned config path must be absolute"
    assert Path(pinned).name == "tailwind.config.js" and Path(pinned).is_file()
