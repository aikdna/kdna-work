"""macOS LaunchAgent plumbing: plist content, launchctl calls, status parsing, CLI surface.

Nothing here touches the real `~/Library/LaunchAgents` or the real launchd domain: `launchctl`
is a recording fake and the home directory is a tmp dir (the same overrides the evidence run
used). That keeps the test safe to run on the Owner's machine while still asserting the exact
argv launchd would receive.
"""

from __future__ import annotations

import json
import os
import plistlib
import stat
import sys
from pathlib import Path

import pytest

from coworker.service import cli, launchd

FAKE_LAUNCHCTL = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LAUNCHCTL_LOG"
if [ "$1" = "print" ]; then
  if [ -n "$FAKE_LAUNCHCTL_PRINT_FILE" ]; then
    cat "$FAKE_LAUNCHCTL_PRINT_FILE"
    exit 0
  fi
  echo "Could not find service in domain for user gui" >&2
  exit 113
fi
if [ -n "$FAKE_LAUNCHCTL_FAIL_ON" ] && [ "$1" = "$FAKE_LAUNCHCTL_FAIL_ON" ]; then
  echo "$FAKE_LAUNCHCTL_FAIL_MSG" >&2
  exit "${FAKE_LAUNCHCTL_EXIT:-5}"
fi
exit 0
"""

LABEL = "com.kdna.work.test"


@pytest.fixture
def fake_launchctl(tmp_path, monkeypatch):
    """A recording `launchctl` on PATH + an override so no real domain is touched."""
    script = tmp_path / "bin" / "launchctl"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(FAKE_LAUNCHCTL, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    calls = tmp_path / "launchctl.calls"
    monkeypatch.setenv("KDNWORK_LAUNCHCTL", str(script))
    monkeypatch.setenv("FAKE_LAUNCHCTL_LOG", str(calls))

    class Fake:
        path = script
        log = calls

        @staticmethod
        def argv() -> list[str]:
            try:
                return calls.read_text(encoding="utf-8").splitlines()
            except OSError:
                return []

    return Fake


def test_install_writes_plist_and_bootstraps_into_the_gui_domain(tmp_path, fake_launchctl):
    home = tmp_path / "home"
    result = launchd.install(
        label=LABEL,
        program_arguments=["/usr/local/bin/kdna-work-server", "--standalone", "--port", "8765"],
        environment={"PATH": "/usr/bin:/bin", "COWORKER_STATE_DIR": str(tmp_path / "state")},
        home=home,
        uid=502,
    )
    assert result["ok"] is True, result
    plist = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    assert plist.exists()
    payload = plistlib.loads(plist.read_bytes())
    assert payload["Label"] == LABEL
    assert payload["ProgramArguments"][0] == "/usr/local/bin/kdna-work-server"
    assert "--standalone" in payload["ProgramArguments"]
    assert payload["RunAtLoad"] is True
    assert payload["KeepAlive"] == {"SuccessfulExit": False, "Crashed": True}
    assert payload["ThrottleInterval"] == launchd.DEFAULT_THROTTLE_SECONDS
    assert payload["StandardOutPath"] == str(
        home / "Library" / "Logs" / "kdnawork" / f"{LABEL}.log"
    )
    assert payload["StandardErrorPath"].endswith(f"{LABEL}.err.log")
    assert (home / "Library" / "Logs" / "kdnawork").is_dir()
    # A plist is world-readable: it must never carry a credential.
    raw = plist.read_bytes()
    assert b"TOKEN" not in raw.upper()
    assert b"api_key" not in raw

    argv = fake_launchctl.argv()
    assert argv[0] == f"bootout gui/502/{LABEL}"
    assert argv[1] == f"bootstrap gui/502 {plist}"
    assert result["requires_login"] is True


def test_install_surfaces_a_bootstrap_failure(tmp_path, fake_launchctl, monkeypatch):
    monkeypatch.setenv("FAKE_LAUNCHCTL_FAIL_ON", "bootstrap")
    monkeypatch.setenv("FAKE_LAUNCHCTL_FAIL_MSG", "Bootstrap failed: 5: Input/output error")
    monkeypatch.setenv("FAKE_LAUNCHCTL_EXIT", "5")
    result = launchd.install(
        label=LABEL,
        program_arguments=["/usr/local/bin/kdna-work-server", "--standalone"],
        home=tmp_path / "home",
        uid=502,
    )
    assert result["ok"] is False
    assert "Bootstrap failed" in result["error"]
    assert result["loaded"] is False


def test_status_parses_launchctl_print(tmp_path, fake_launchctl, monkeypatch):
    printed = tmp_path / "print.txt"
    printed.write_text(
        "\tgui/502/com.kdna.work.test = {\n"
        "\tstate = running\n"
        "\tpid = 4242\n"
        "\tlast exit code = 0\n"
        "\tprogram = /usr/local/bin/kdna-work-server\n"
        "\t}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FAKE_LAUNCHCTL_PRINT_FILE", str(printed))
    launchd.install(
        label=LABEL,
        program_arguments=["/usr/local/bin/kdna-work-server", "--standalone"],
        home=tmp_path / "home",
        uid=502,
    )
    status = launchd.status(label=LABEL, home=tmp_path / "home", uid=502)
    assert status["plist_installed"] is True
    assert status["loaded"] is True
    assert status["launchd"] == {
        "state": "running",
        "pid": 4242,
        "last_exit_code": 0,
        "program": "/usr/local/bin/kdna-work-server",
    }
    assert status["keep_alive"] == {"SuccessfulExit": False, "Crashed": True}


def test_uninstall_bootouts_and_removes_the_plist(tmp_path, fake_launchctl):
    home = tmp_path / "home"
    launchd.install(
        label=LABEL,
        program_arguments=["/usr/local/bin/kdna-work-server", "--standalone"],
        home=home,
        uid=502,
    )
    plist = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    assert plist.exists()
    result = launchd.uninstall(label=LABEL, home=home, uid=502)
    assert result["ok"] is True and result["plist_removed"] is True
    assert not plist.exists()
    assert f"bootout gui/502/{LABEL}" in fake_launchctl.argv()


def test_cli_install_json_reports_login_semantics_and_argv(tmp_path, fake_launchctl, capsys):
    code = cli.main(
        [
            "install",
            "--label",
            LABEL,
            "--home",
            str(tmp_path / "home"),
            "--state-dir",
            str(tmp_path / "state"),
            "--server-bin",
            "/opt/kdna/bin/kdna-work-server",
            "--port",
            "8765",
            "--json",
        ]
    )
    assert code == 0, capsys.readouterr()
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["requires_login"] is True
    assert payload["program_arguments"][:2] == [
        "/opt/kdna/bin/kdna-work-server",
        "--standalone",
    ]
    assert "--port" in payload["program_arguments"]
    assert payload["state_dir"] == str(tmp_path / "state")
    plist = plistlib.loads(Path(payload["plist"]).read_bytes())
    assert plist["EnvironmentVariables"]["COWORKER_STATE_DIR"] == str(tmp_path / "state")
    assert "COWORKER_API_TOKEN" not in plist["EnvironmentVariables"]


def test_program_arguments_use_the_current_interpreter_when_not_frozen():
    argv = cli.default_program_arguments(8765, cwd="/tmp/ws")
    assert argv[0] == sys.executable and os.path.isabs(argv[0])
    assert argv[1:3] == ["-m", "coworker.server.run"]
    assert "--standalone" in argv and "--port" in argv and "8765" in argv
    assert argv[argv.index("--cwd") + 1] == "/tmp/ws"


def test_service_environment_carries_no_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    env = cli.service_environment(state_dir=str(tmp_path / "state"), label=LABEL)
    assert env["COWORKER_STATE_DIR"] == str(tmp_path / "state")
    assert env["KDNWORK_SERVICE_LABEL"] == LABEL
    assert env["PATH"] == "/usr/bin:/bin"
    assert not any("TOKEN" in key.upper() for key in env)
