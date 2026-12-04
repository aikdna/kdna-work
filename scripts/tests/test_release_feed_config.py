"""Public release pipeline, version alignment, brand hygiene, and legal tests.

Verifies:
  1. `.github/workflows/release.yml` and `.github/workflows/ci.yml` parse as valid
     YAML, run exclusively on GitHub-hosted runners (zero self-hosted labels),
     declare least-privilege `permissions: contents: read`, and guard
     `KDNAWORK_UPDATE_FEED_BASE_URL` on macOS and Windows release builds.
  2. `kdna-work/packaging/build_dmg.sh` passes `bash -n` and verifies the assembled DMG.
     Tauri bundles the original license and attribution resources.
  3. `kdna-work/pyproject.toml`, `tauri.conf.json`, `package.json`, and `Cargo.toml`
     share the exact same release version (`0.1.2`).
  4. `kdna-work/surfaces/gui/src-tauri/Info.plist` parses as valid plist XML with
     zero legacy `OpenWorker` brand residue and uses `KDNA Work`.
  5. Open-source legal files (`LICENSE`, `NOTICE`, `TRADEMARK.md`, `SECURITY.md`,
     `vendor/kdna-python-sdk/LICENSE`) are intact and the retired proprietary
     `docs/legal/EULA-DRAFT.md` is absent.
"""

from __future__ import annotations

import json
import plistlib
import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CI_YML = ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_YML = ROOT / ".github" / "workflows" / "release.yml"
BUILD_DMG_SH = ROOT / "kdna-work" / "packaging" / "build_dmg.sh"
UPDATER_RS = ROOT / "kdna-work" / "surfaces" / "gui" / "src-tauri" / "src" / "updater.rs"
PYPROJECT = ROOT / "kdna-work" / "pyproject.toml"
TAURI_CONF = ROOT / "kdna-work" / "surfaces" / "gui" / "src-tauri" / "tauri.conf.json"
GUI_PKG = ROOT / "kdna-work" / "surfaces" / "gui" / "package.json"
CARGO_TOML = ROOT / "kdna-work" / "surfaces" / "gui" / "src-tauri" / "Cargo.toml"
INFO_PLIST = ROOT / "kdna-work" / "surfaces" / "gui" / "src-tauri" / "Info.plist"
ROOT_LICENSE = ROOT / "LICENSE"
NOTICE_FILE = ROOT / "NOTICE"
TRADEMARK_FILE = ROOT / "TRADEMARK.md"
SECURITY_FILE = ROOT / "SECURITY.md"
VENDOR_SDK_LICENSE = ROOT / "vendor" / "kdna-python-sdk" / "LICENSE"
RETIRED_EULA = ROOT / "docs" / "legal" / "EULA-DRAFT.md"


def test_updater_rs_and_build_dmg_syntax():
    updater_src = UPDATER_RS.read_text(encoding="utf-8")
    assert 'option_env!("KDNAWORK_UPDATE_FEED_BASE_URL")' in updater_src

    dmg_src = BUILD_DMG_SH.read_text(encoding="utf-8")
    assert 'make_macos_dmg.py" "$APP_BUNDLE" "$DMG" --verify' in dmg_src

    syntax = subprocess.run(["bash", "-n", str(BUILD_DMG_SH)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr


def test_macos_app_bundles_original_license_resources():
    resources = json.loads(TAURI_CONF.read_text(encoding="utf-8"))["bundle"]["resources"]
    by_destination = {destination: source for source, destination in resources.items()}
    for destination, original in {
        "LICENSE": ROOT_LICENSE,
        "NOTICE": NOTICE_FILE,
        "TRADEMARK.md": TRADEMARK_FILE,
        "third-party-licenses/OpenWorker-MIT.txt": ROOT / "kdna-work/LICENSE",
        "third-party-licenses/Manrope-OFL.txt": TAURI_CONF.parent.parent / "src/fonts/OFL.txt",
        "third-party-licenses/kdna-reader-notices":
            TAURI_CONF.parent.parent / "vendor/kdna-reader-browser/distribution-notices",
    }.items():
        source = (TAURI_CONF.parent / by_destination[destination]).resolve(strict=True)
        assert source == original


def test_workflows_are_github_hosted_and_least_privilege():
    for wf_path in (CI_YML, RELEASE_YML):
        raw = wf_path.read_text(encoding="utf-8")
        parsed = yaml.safe_load(raw)
        assert isinstance(parsed, dict) and "jobs" in parsed
        assert parsed.get("permissions") == {"contents": "read"}, f"{wf_path.name} missing read-only top-level permissions"
        assert "self-hosted" not in raw.lower()
        for job_name, job in parsed["jobs"].items():
            runs_on = str(job.get("runs-on") or "")
            assert any(
                allowed in runs_on for allowed in ("ubuntu-latest", "macos-", "windows-", "matrix.os")
            ), f"{wf_path.name}:{job_name} unexpected runs-on: {runs_on!r}"


def test_release_workflow_yaml_forwards_and_guards_update_feed():
    raw = RELEASE_YML.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict) and "jobs" in parsed

    build_job = parsed["jobs"]["build"]
    win_job = parsed["jobs"]["windows"]
    release_job = parsed["jobs"]["release"]
    assert "'release-signing' || 'release-build'" in build_job["environment"]
    assert release_job.get("environment") == "release-signing"
    assert release_job.get("permissions") == {"contents": "write"}
    assert "${{ github.repository }}" in str((release_job.get("env") or {}).get("RELEASE_REPO", ""))

    mac_step = next(s for s in build_job["steps"] if s.get("name") == "Build .dmg (macOS)")
    win_step = next(s for s in win_job["steps"] if s.get("name") == "Build .msi + NSIS .exe (Windows)")

    for step in (mac_step, win_step):
        env = step.get("env") or {}
        assert "KDNAWORK_UPDATE_FEED_BASE_URL" in env
        assert "vars.KDNAWORK_UPDATE_FEED_BASE_URL" in str(env["KDNAWORK_UPDATE_FEED_BASE_URL"])
        assert "KDNAWORK_ALLOW_NO_UPDATE_FEED" in env
        run_script = str(step.get("run") or "")
        assert "KDNAWORK_UPDATE_FEED_BASE_URL" in run_script
        assert "refs/tags/" in run_script
    assert '"?" not in raw and "#" not in raw' in str(mac_step.get("run") or "")
    assert "Tag releases require Apple notarization credentials" in mac_step["run"]
    stage = next(s for s in build_job["steps"] if s.get("name") == "Stage artifacts (versioned + stable names)")
    assert 'xcrun stapler validate "${installers[0]}"' in stage["run"]
    assert set(release_job["needs"]) == {"build", "windows"}


def test_first_manual_release_does_not_trigger_automated_packaging():
    events = yaml.load(RELEASE_YML.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)["on"]
    assert events["push"]["tags"] == ["v*", "!v0.1.2"]
    assert "workflow_dispatch" in events


def test_version_metadata_aligned_across_all_manifests():
    tauri_version = json.loads(TAURI_CONF.read_text(encoding="utf-8"))["version"]
    gui_pkg_version = json.loads(GUI_PKG.read_text(encoding="utf-8"))["version"]

    pyproject_match = re.search(r'^version\s*=\s*"([^"]+)"', PYPROJECT.read_text(encoding="utf-8"), re.M)
    assert pyproject_match, "pyproject.toml version not found"
    pyproject_version = pyproject_match.group(1)

    cargo_match = re.search(r'^version\s*=\s*"([^"]+)"', CARGO_TOML.read_text(encoding="utf-8"), re.M)
    assert cargo_match, "Cargo.toml version not found"
    cargo_version = cargo_match.group(1)

    assert pyproject_version != "0.0.0"
    assert pyproject_version == tauri_version == gui_pkg_version == cargo_version


def test_info_plist_has_zero_openworker_brand_residue():
    raw_bytes = INFO_PLIST.read_bytes()
    raw_text = raw_bytes.decode("utf-8")
    assert "openworker" not in raw_text.lower()

    data = plistlib.loads(raw_bytes)
    expected_keys = {
        "NSMicrophoneUsageDescription",
        "NSDesktopFolderUsageDescription",
        "NSDocumentsFolderUsageDescription",
        "NSDownloadsFolderUsageDescription",
        "NSPhotoLibraryUsageDescription",
    }
    assert expected_keys <= set(data.keys())
    for key in expected_keys:
        val = str(data[key])
        assert "KDNA Work" in val, f"{key} missing KDNA Work brand"
        assert "openworker" not in val.lower()


def test_open_source_legal_surface_and_trademark_policy():
    assert not RETIRED_EULA.exists(), "Retired proprietary EULA-DRAFT.md must not exist in OSS repo"

    license_text = ROOT_LICENSE.read_text(encoding="utf-8")
    assert "Apache License" in license_text
    assert VENDOR_SDK_LICENSE.is_file()
    assert "Apache License" in VENDOR_SDK_LICENSE.read_text(encoding="utf-8")

    trademark_text = TRADEMARK_FILE.read_text(encoding="utf-8")
    assert "Apache License" in trademark_text
    assert "https://github.com/aikdna/kdna-work/releases" in trademark_text

    notice_text = NOTICE_FILE.read_text(encoding="utf-8")
    assert "kdna-work/LICENSE" in notice_text
    assert "openworker/LICENSE" not in notice_text
    assert "OpenWorker" in notice_text
    assert "Manrope" in notice_text
    assert "SIL Open Font License" in notice_text

    security_text = SECURITY_FILE.read_text(encoding="utf-8")
    assert "https://github.com/aikdna/kdna-work/security/advisories/new" in security_text
