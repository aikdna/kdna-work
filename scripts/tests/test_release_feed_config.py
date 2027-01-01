"""Public release pipeline, version alignment, brand hygiene, and legal tests.

Verifies:
  1. `.github/workflows/release.yml` and `.github/workflows/ci.yml` parse as valid
     YAML, run exclusively on GitHub-hosted runners (zero self-hosted labels),
     declare least-privilege `permissions: contents: read`, and guard
     `KDNAWORK_UPDATE_FEED_BASE_URL` on macOS and Windows release builds.
  2. `kdna-work/packaging/build_dmg.sh` passes `bash -n` and verifies the assembled DMG.
     Tauri bundles the original license and attribution resources.
  3. `kdna-work/pyproject.toml`, `tauri.conf.json`, `package.json`, and `Cargo.toml`
     share the exact same release version.
  4. `kdna-work/surfaces/gui/src-tauri/Info.plist` parses as valid plist XML with
     zero legacy `OpenWorker` brand residue and uses `KDNA Work`.
  5. Open-source legal files (`LICENSE`, `NOTICE`, `TRADEMARK.md`, `SECURITY.md`)
     are intact, the retired `vendor/kdna-python-sdk` directory is absent, and
     the retired proprietary `docs/legal/EULA-DRAFT.md` is absent.
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
from pathlib import Path

import pytest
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
RETIRED_VENDOR_SDK = ROOT / "vendor" / "kdna-python-sdk"
RETIRED_EULA = ROOT / "docs" / "legal" / "EULA-DRAFT.md"


def test_updater_rs_and_build_dmg_syntax():
    updater_src = UPDATER_RS.read_text(encoding="utf-8")
    assert 'option_env!("KDNAWORK_UPDATE_FEED_BASE_URL")' in updater_src
    assert 'option_env!("KDNAWORK_UPDATE_TEST_FEED_BASE_URL")' in updater_src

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
    linux_job = parsed["jobs"]["linux"]
    release_job = parsed["jobs"]["release"]
    assert "import aisuite" not in raw
    for job in (build_job, win_job, linux_job):
        assert "'release-signing' || 'release-build'" in job["environment"]
    assert "workflow_dispatch" in str(win_job.get("if") or "")
    assert "workflow_dispatch" in str(linux_job.get("if") or "")
    assert release_job.get("environment") == "release-signing"
    assert release_job.get("permissions") == {"contents": "write"}
    assert "${{ github.repository }}" in str((release_job.get("env") or {}).get("RELEASE_REPO", ""))

    mac_step = next(s for s in build_job["steps"] if s.get("name") == "Build .dmg (macOS)")
    win_step = next(s for s in win_job["steps"] if s.get("name") == "Build .msi + NSIS .exe (Windows)")
    linux_step = next(s for s in linux_job["steps"] if s.get("name") == "Build .AppImage + .deb (Linux)")

    win_native = next(s for s in win_job["steps"] if s.get("name") == "Prepare pinned KDNA native runtime (Windows)")
    linux_native = next(s for s in linux_job["steps"] if s.get("name") == "Prepare pinned KDNA native runtime (Linux)")
    assert "prepare_kdna_native.py" in str(win_native.get("run") or "")
    assert "prepare_kdna_native.py" in str(linux_native.get("run") or "")

    for step in (mac_step, win_step, linux_step):
        env = step.get("env") or {}
        assert "COWORKER_KDNA_NATIVE_BUNDLE" in env
        for variable in ("KDNAWORK_UPDATE_FEED_BASE_URL", "KDNAWORK_UPDATE_TEST_FEED_BASE_URL"):
            assert f"vars.{variable}" in env[variable]
        assert "KDNAWORK_ALLOW_NO_UPDATE_FEED" in env
        run_script = str(step.get("run") or "")
        assert "KDNAWORK_UPDATE_FEED_BASE_URL" in run_script
        assert "KDNAWORK_UPDATE_TEST_FEED_BASE_URL" in run_script
        assert "refs/tags/" in run_script
    assert '"?" not in raw and "#" not in raw' in str(mac_step.get("run") or "")
    assert "Tag releases require Apple notarization credentials" in mac_step["run"]
    assert "SIDECAR_HYGIENE_FAILED" in str(linux_step.get("run") or "")
    stage = next(s for s in build_job["steps"] if s.get("name") == "Stage artifacts (versioned + stable names)")
    assert 'xcrun stapler validate "${installers[0]}"' in stage["run"]
    assert set(release_job["needs"]) == {"build", "windows", "linux"}
    r2_step = next(s for s in release_job["steps"] if "R2" in str(s.get("name") or ""))
    r2_run = str(r2_step.get("run") or "")
    assert "${R2_PREFIX}/${VERSION}/${name}" in r2_run
    assert "${R2_PREFIX}/v${VERSION}/" not in raw
    assert "--asset-base-url" in r2_run
    assert "public, max-age=60, must-revalidate" in r2_run
    assert "public, max-age=31536000, immutable" in r2_run


def test_make_update_manifest_supports_asset_base_url_and_linux_x86_64(tmp_path):
    script = ROOT / "kdna-work" / "packaging" / "make_update_manifest.py"
    for name in ("kdna-work-macos-aarch64.app.tar.gz", "kdna-work-linux-x86_64.AppImage"):
        (tmp_path / name).write_bytes(b"fixture")
        (tmp_path / f"{name}.sig").write_text(f"sig-{name}\n", encoding="utf-8")

    out_mirror = tmp_path / "mirror-latest.json"
    res = subprocess.run(
        [
            "python3",
            str(script),
            "--version",
            "0.1.7",
            "--tag",
            "v0.1.7",
            "--dist",
            str(tmp_path),
            "--asset-base-url",
            "https://dl.aikdna.com/work/0.1.7/",
            "--out",
            str(out_mirror),
            "--notes",
            "KDNA Work 0.1.7 Preview",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    doc = json.loads(out_mirror.read_text(encoding="utf-8"))
    assert doc["version"] == "0.1.7"
    assert set(doc["platforms"]) == {"darwin-aarch64", "linux-x86_64"}
    assert doc["platforms"]["darwin-aarch64"]["url"] == "https://dl.aikdna.com/work/0.1.7/kdna-work-macos-aarch64.app.tar.gz"
    assert doc["platforms"]["linux-x86_64"]["url"] == "https://dl.aikdna.com/work/0.1.7/kdna-work-linux-x86_64.AppImage"

    bad = subprocess.run(
        [
            "python3",
            str(script),
            "--version",
            "0.1.7",
            "--tag",
            "v0.1.7",
            "--dist",
            str(tmp_path),
            "--asset-base-url",
            "http://dl.aikdna.com/work/0.1.7",
            "--out",
            str(tmp_path / "bad.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0


@pytest.mark.parametrize(
    ("tag_suffix", "stable", "test", "opt_out", "expected"),
    [
        ("", "https://stable.example.com", "https://test.example.com", "", ("stable", True, False)),
        ("-test", "https://stable.example.com", "https://test.example.com", "", ("test", False, True)),
        ("-test", "https://stable.example.com", "", "", None),
        ("-test", "https://stable.example.com", "", "1", ("test", False, False)),
        ("", "", "https://test.example.com", "", None),
        ("", "", "https://test.example.com", "1", ("stable", False, False)),
        ("-test", "https://stable.example.com", "http://test.example.com", "", None),
    ],
)
def test_macos_tag_bakes_only_the_requested_update_feed(tag_suffix, stable, test, opt_out, expected):
    steps = yaml.safe_load(RELEASE_YML.read_text(encoding="utf-8"))["jobs"]["build"]["steps"]
    build = next(step["run"] for step in steps if step.get("name") == "Build .dmg (macOS)")
    # Run the workflow's actual feed and signing checks without invoking the build.
    configure, separator, _ = build.partition("for v in APPLE_CERTIFICATE ")
    assert separator
    probe = """python3 -c 'import json, os; print(json.dumps([
    os.environ["KDNAWORK_UPDATE_CHANNEL"],
    "KDNAWORK_UPDATE_FEED_BASE_URL" in os.environ,
    "KDNAWORK_UPDATE_TEST_FEED_BASE_URL" in os.environ
]))'
"""
    tag = f"v0.1.3{tag_suffix}"
    result = subprocess.run(
        ["bash", "-e", "-c", configure + probe],
        env={
            "PATH": os.environ["PATH"],
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_REF": f"refs/tags/{tag}",
            "GITHUB_REF_NAME": tag,
            "KDNAWORK_UPDATE_FEED_BASE_URL": stable,
            "KDNAWORK_UPDATE_TEST_FEED_BASE_URL": test,
            "KDNAWORK_ALLOW_NO_UPDATE_FEED": opt_out,
            "APPLE_CERTIFICATE": "fixture",
            "APPLE_SIGNING_IDENTITY": "Developer ID Application: fixture",
            "APPLE_API_KEY_CONTENT": "fixture",
            "APPLE_API_KEY": "fixture",
            "APPLE_API_ISSUER": "fixture",
            "TAURI_SIGNING_PRIVATE_KEY": "fixture",
        },
        text=True,
        capture_output=True,
    )
    if expected is None:
        assert result.returncode != 0
        assert "KDNAWORK_UPDATE_" in result.stdout + result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert tuple(json.loads(result.stdout.splitlines()[-1])) == expected


def test_release_stages_test_as_an_independent_draft_prerelease():
    steps = yaml.safe_load(RELEASE_YML.read_text(encoding="utf-8"))["jobs"]["release"]["steps"]
    release = next(step["with"] for step in steps if step.get("uses", "").startswith("softprops/"))
    assert release["draft"] is True
    assert release["prerelease"] == "${{ endsWith(github.ref_name, '-test') }}"
    assert release["make_latest"] == "${{ endsWith(github.ref_name, '-test') && 'false' || '' }}"
    compose = next(step["run"] for step in steps if step.get("name", "").startswith("Compose the auto-update"))
    assert 'VERSION="${VERSION%-test}"' in compose
    assert '--channel "$CHANNEL"' in compose
    assert "/releases/latest/download/" not in compose


def test_locally_signed_releases_do_not_trigger_automated_packaging():
    events = yaml.load(RELEASE_YML.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)["on"]
    assert events["push"]["tags"] == ["v*", "!v0.1.2", "!v0.1.3", "!v0.1.4", "!v0.1.5", "!v0.1.6", "!v0.1.7", "!v0.1.8", "!v0.1.9", "!v0.2.0", "!v0.2.1", "!v0.2.2", "!v0.3.0", "!v0.3.1"]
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
    assert not RETIRED_VENDOR_SDK.exists(), "Retired vendor/kdna-python-sdk must not exist"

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
