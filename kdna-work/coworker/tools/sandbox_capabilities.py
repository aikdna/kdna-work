"""Capabilities the sandbox cannot carry on this host — refused by name, never failed opaquely.

Track G · WG-08 (owner ruling 2026-09-25: **explicit refusal plus a visible explanation**). G3 ②
put the general execution path inside the macOS profile, and WG-07 stopped it inheriting the host
environment. What remained is a class of commands the profile *cannot* run on some hosts — the
measured one here is `git`:

| stage | measured result |
| --- | --- |
| profile as written | rc=1 `xcrun: unable to load libxcrun … file system sandbox blocked open()` |
| + the active developer dir readable | rc=71 `couldn't create cache file '/tmp/xcrun_db-…' (Operation not permitted)` |
| + its parent readable | rc=69 `You have not agreed to the Xcode license agreements` |
| same host, unsandboxed | `git version 2.50.1` — fine |

Running it anyway gives the person an opaque toolchain error and invites the wrong fix ("turn the
sandbox off"). So: the capability is **probed for real** (the probe command is executed *inside*
the profile, not inferred), the result is carried into the decision and the status surface, and a
command whose head needs a missing capability is **refused before it runs** with the measured
reason and the way forward. Nothing here relaxes the profile or reaches outside it.

How the head is found, and what that costs:

* the probe costs one short sandboxed command per profile (cached for the process), because a
  guessed capability list would be exactly the kind of stale claim this repository keeps finding;
* the check walks each segment's **head** through assignments and wrappers using an explicit table
  of each wrapper's flags (`env GIT_PAGER=cat git …`, `sudo -u root git …`, `xargs -n 1 git …`);
* **a flag the table does not describe ends the walk** and the head is reported as unknown — the
  call keeps today's behaviour instead of getting a refusal (see `_wrapper_flag_cost`). Detection
  is therefore strictly additive: it can turn an opaque failure into a named refusal, never the
  reverse, and it can never refuse a command whose head it cannot prove.

Named limits (measured, not "covered"): a program that calls `git` from inside itself
(`python3 -c "subprocess.run(['git', …])"`) is not detected here, and neither is a command that
hides the head inside a shell string (`sh -c 'git status'`, `bash -lc …`): the table does not claim
to follow those, and each keeps today's card-then-refuse behaviour. Both are recorded in the unit's
evidence pack instead of being papered over.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .local_sandbox import SANDBOX_EXECUTABLE, sandbox_available

#: The known capabilities, as data: the command heads that need them, the probe that measures the
#: real host, and the two sentences a refusal shows. A new entry must come with a measured probe.
CAPABILITIES: dict[str, dict[str, Any]] = {
    "git": {
        "commands": ("git",),
        "probe": ("git", "--version"),
        "text": (
            "档内无法运行 git：本机实测 Xcode 工具链的 libxcrun 被档拦、xcrun 缓存无处可写、"
            "~/.gitconfig 读取被拒（最后还会撞上 Xcode 许可）。这里选择**显式拒绝**，"
            "而不是绕过沙箱或退回不设限执行。"
        ),
        "next_step": (
            "要跑 git：用容器后端（[executor].backend = container，隔离由容器提供），"
            "或明确接受不设限会话（[executor].interactive_fallback = true 且把后端设为 local）。"
        ),
    },
}

#: Wrappers that may stand in front of the real command, with the flags that consume a **separate
#: value** and those that take none. This table is what makes the two named misses detectable
#: (`env GIT_PAGER=cat git …` — an assignment after the wrapper; `sudo -u root git …` — a wrapper's
#: own argument) while keeping the walk **strictly additive**:
#:
#: * a flag that is not in the table stops the walk and the head is reported as unknown, so the
#:   call keeps today's behaviour (a card) instead of a guess;
#: * a flag that takes a value must be listed as such, or its value would look like the command
#:   (`sudo -u git …` would name `git` as the executable — a **false refusal**). The tests pin
#:   exactly that case.
#:
#: **Why not reuse `risk._WRAPPERS`.** `coworker/risk.py` has a wrapper table too, for the hard
#: floor's walker, and it errs the *other* way on purpose: it skips any `-`-prefixed token it does
#: not recognise and follows a `sh -c '…'` payload, because there a missed name is a missed floor.
#: Here a wrong name is a **false refusal** — a command the sandbox can run, refused by us — so an
#: undescribed flag has to stop the walk. Same shape, opposite fail direction; sharing one table
#: would silently pick one of the two.
_WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "sudo": frozenset({
        "-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt", "-C", "--close-from",
        "-D", "--chdir", "-R", "--chroot", "-T", "--command-timeout", "-U", "--other-user",
        "-r", "--role", "-t", "--type", "-c",
    }),
    "doas": frozenset({"-u", "--user", "-C", "--config"}),
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "nohup": frozenset(),
    "setsid": frozenset(),
    "nice": frozenset({"-n", "--adjustment"}),
    "ionice": frozenset({"-c", "--class", "-n", "--classdata", "-p", "--pid"}),
    "time": frozenset({"-o", "--output", "-f", "--format"}),
    "command": frozenset(),
    "exec": frozenset({"-a", "--argv0"}),
    "xargs": frozenset({
        "-a", "--arg-file", "-d", "--delimiter", "-E", "--eof", "-I", "--replace", "-i",
        "-L", "--max-lines", "-n", "--max-args", "-P", "--max-procs", "-s", "--max-chars",
    }),
    "stdbuf": frozenset({"-i", "--input", "-o", "--output", "-e", "--error"}),
}

_WRAPPER_BOOL_FLAGS: dict[str, frozenset[str]] = {
    "sudo": frozenset({
        "-A", "--askpass", "-b", "--background", "-E", "--preserve-env", "-e", "--edit",
        "-H", "--set-home", "-i", "--login", "-K", "--remove-timestamp", "-k", "--reset-timestamp",
        "-n", "--non-interactive", "-P", "--preserve-groups", "-S", "--stdin", "-s", "--shell",
        "-V", "--version", "--help", "--validate", "--no-update", "-v",
    }),
    "doas": frozenset({"-n", "--non-interactive", "-s", "--shell", "-L", "--no-pass"}),
    "env": frozenset({"-i", "--ignore-environment", "-0", "--null", "-v", "--debug"}),
    "nohup": frozenset({"--help", "--version"}),
    "setsid": frozenset({"-c", "--ctty", "-f", "--fork", "-w", "--wait"}),
    "nice": frozenset({"--help", "--version"}),
    "ionice": frozenset({"-t", "--ignore", "--help", "--version"}),
    "time": frozenset({"-p", "--portability", "-a", "--append", "-v", "--verbose"}),
    "command": frozenset({"-p", "-v", "-V"}),
    "exec": frozenset({"-c", "-l", "--help"}),
    "xargs": frozenset({
        "-o", "--open-tty", "-p", "--interactive", "-r", "--no-run-if-empty", "-t", "--verbose",
        "-x", "--exit", "-0", "--null", "--help", "--version",
    }),
    "stdbuf": frozenset({"--help", "--version"}),
}

#: The wrapper names (kept as the name set other code and tests read).
_WRAPPERS = frozenset(_WRAPPER_VALUE_FLAGS)
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_SEGMENT = re.compile(r"[;&|\n]")

#: profile fingerprint + cwd → the measured gaps. One probe per profile per process: a session
#: build must not pay for it twice, and the answer depends on nothing else.
_CACHE: dict[str, tuple[dict[str, Any], ...]] = {}


def _wrapper_flag_cost(wrapper: str, token: str) -> Optional[int]:
    """Tokens a wrapper's own flag consumes: ``0`` = not a flag, ``None`` = unknowable.

    ``None`` is the conservative answer and it is what keeps this walk strictly additive: a flag
    this table does not describe could take a value, and if it did, the value would be mistaken for
    the command (`sudo -u git …` names a *user* named git). Guessing there would create false
    refusals, which is the one outcome that must not happen.
    """
    values = _WRAPPER_VALUE_FLAGS[wrapper]
    booleans = _WRAPPER_BOOL_FLAGS[wrapper]
    if not token.startswith("-") or token == "-":
        return 0
    if token.startswith("--"):
        name = token.split("=", 1)[0]
        if "=" in token:                      # `--user=root` / `--preserve-env=FOO`
            return 1 if (name in values or name in booleans) else None
        return 1 if name in booleans else (2 if name in values else None)
    if token in values:
        return 2                              # `-u root`
    if token[:2] in values:
        return 1                              # attached value: `-uroot`
    if token in booleans:
        return 1
    if all(("-" + char) in booleans for char in token[1:]):
        return 1                              # a cluster like `-ni`
    return None


def _head(tokens: Iterable[str]) -> Optional[str]:
    """The executable a simple command runs, after assignments and wrappers (basename).

    `env GIT_PAGER=cat git …` and `sudo -u root git …` both resolve to `git`; anything the table
    cannot resolve resolves to ``None`` — the pre-existing "ask the person" behaviour.
    """
    rest = [token for token in tokens]
    while rest and _ASSIGNMENT.match(rest[0]):
        rest.pop(0)
    for _ in range(8):
        if not rest:
            return None
        head = rest[0].rsplit("/", 1)[-1]
        if head not in _WRAPPERS:
            return head
        rest.pop(0)
        end_of_flags = False
        while rest:
            token = rest[0]
            if token == "--" and not end_of_flags:
                rest.pop(0)
                end_of_flags = True
                continue
            # `env` is the one wrapper whose own arguments may include assignments.
            if head == "env" and _ASSIGNMENT.match(token):
                rest.pop(0)
                continue
            cost = 0 if end_of_flags else _wrapper_flag_cost(head, token)
            if cost is None:
                return None                   # an undescribed flag: the head is unknowable
            if cost == 0:
                break
            del rest[:cost]
    return None


def command_capability(command: str) -> Optional[str]:
    """The known capability a command's head needs, or ``None``.

    Every segment is checked, so `cd x && git log` counts. Quoting is approximated (a separator
    inside a quoted argument may split a segment); that can only *miss* a detection, and a missed
    detection leaves today's behaviour — an opaque failure inside the profile — exactly as it is.
    """
    if not command or not str(command).strip():
        return None
    for chunk in _SEGMENT.split(str(command)):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            tokens = shlex.split(chunk)
        except ValueError:
            tokens = chunk.split()
        head = _head(tokens)
        if not head:
            continue
        for capability, spec in CAPABILITIES.items():
            if head in spec["commands"]:
                return capability
    return None


def _run_probe(profile: str, cwd: str, probe: tuple[str, ...], timeout: float):
    """Run one probe command inside the profile. The only effect allowed here is the probe."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", ""),
           "TMPDIR": os.environ.get("TMPDIR", "/tmp"), "TERM": "dumb", "LANG": "C.UTF-8"}
    return subprocess.run(
        [SANDBOX_EXECUTABLE, "-p", profile, "/bin/sh", "-c", " ".join(probe)],
        cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env,
    )


def probe_capabilities(
    profile: str,
    *,
    cwd: str | Path,
    timeout: float = 20.0,
    runner: Optional[Callable[..., Any]] = None,
) -> tuple[dict[str, Any], ...]:
    """Which known capabilities this profile cannot carry on this host, measured now.

    ``runner`` exists for tests; production uses :func:`_run_probe`. Returns ``()`` when the
    machine has no sandbox tool at all (then there is no sandbox to be missing capabilities in).
    """
    if not sandbox_available():
        return ()
    key = hashlib.sha256(profile.encode("utf-8")).hexdigest()[:16] + "|" + str(cwd)
    if key in _CACHE:
        return _CACHE[key]
    run = runner or _run_probe
    gaps: list[dict[str, Any]] = []
    for capability, spec in CAPABILITIES.items():
        try:
            proc = run(profile, str(cwd), tuple(spec["probe"]), timeout)
        except Exception as exc:  # noqa: BLE001 — an unrunnable probe is a gap, not a crash
            gaps.append({**_gap(capability), "detail": f"probe failed: {type(exc).__name__}"})
            continue
        if getattr(proc, "returncode", 1) != 0:
            raw = f"{proc.stdout or ''}{proc.stderr or ''}".strip().replace("\n", " ")
            gaps.append({**_gap(capability), "detail": raw[:200] or "non-zero exit"})
    _CACHE[key] = tuple(gaps)
    return _CACHE[key]


def _gap(capability: str) -> dict[str, Any]:
    spec = CAPABILITIES[capability]
    return {
        "capability": capability,
        "reason": "sandbox_capability_denied",
        "text": spec["text"],
        "next_step": spec["next_step"],
        "detail": "",
    }


def _field(gap: Any, key: str) -> str:
    """Read a gap by key or attribute — a duck-typed gap (a stub, a future store row) must not
    crash a refusal."""
    value = gap.get(key) if isinstance(gap, dict) else getattr(gap, key, "")
    return str(value or "")


def refusal_sentence(gap: Any) -> str:
    """The one sentence a refusal shows: what this profile cannot carry, and the way forward.

    Shared by the executor's refusal payload and by the permission funnel (WG-08 follow-up:
    skip the card for a command that could only be refused), so the card that is *not* shown
    and the command that would have been refused say the same thing.
    """
    sentence = f"{_field(gap, 'text')} {_field(gap, 'next_step')}".strip()
    if _field(gap, "detail"):
        sentence += f"（实测：{_field(gap, 'detail')}）"
    return sentence


def refusal_payload(command: str, cwd: str, gap: dict[str, Any]) -> dict[str, Any]:
    """The executor-shaped refusal for a command that needs a capability this profile lacks.

    Same shape the shell tool already understands for a refusal (`refused` + `error` + a sentence
    in `output`), so the model and the audit row both read the measured reason instead of a
    toolchain error, and nothing ran.
    """
    def field(key: str) -> str:
        return _field(gap, key)

    return {
        "command": command,
        "cwd": cwd,
        "exit_code": None,
        "output": refusal_sentence(gap),
        "timed_out": False,
        "truncated": False,
        "refused": True,
        "error": "sandbox_capability_denied",
        "capability": field("capability"),
        "detail": field("detail"),
    }
