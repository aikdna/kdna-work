"""F4-2b1 packaging — layout discovery and pin enforcement."""

from __future__ import annotations

import importlib.util
import json
import os
import plistlib
import runpy
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load_stage():
    path = REPO / "packaging" / "stage_kdna_native.py"
    spec = importlib.util.spec_from_file_location("stage_kdna_native_tested", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


stage = _load_stage()


def test_macos_app_requires_both_alternate_handlers_with_no_type_export(tmp_path):
    checker = REPO / "packaging" / "check_macos_kdna_associations.py"
    check = runpy.run_path(str(checker))["check_macos_kdna_associations"]
    app = tmp_path / "kdna work.app"
    info_path = app / "Contents" / "Info.plist"
    info_path.parent.mkdir(parents=True)
    work_type = "com.aikdna.kdna.asset"
    reader_type = "private.kdna.judgment-asset"
    work = {
        "LSItemContentTypes": [work_type], "CFBundleTypeRole": "Editor",
        "LSHandlerRank": "Alternate", "CFBundleTypeExtensions": ["kdna"],
    }
    reader = {
        "LSItemContentTypes": [reader_type], "CFBundleTypeRole": "Viewer",
        "LSHandlerRank": "Alternate",
    }
    info = {"CFBundleDocumentTypes": [work]}
    info_path.write_bytes(plistlib.dumps(info))
    with pytest.raises(SystemExit, match="expected one Alternate Viewer"):
        check(app)

    info["CFBundleDocumentTypes"].append(reader)
    info_path.write_bytes(plistlib.dumps(info))
    check(app)

    work["LSHandlerRank"] = "Owner"
    info_path.write_bytes(plistlib.dumps(info))
    with pytest.raises(SystemExit, match="expected one Alternate Editor/Viewer"):
        check(app)

    work["LSHandlerRank"] = "Alternate"
    reader["LSHandlerRank"] = "Owner"
    info_path.write_bytes(plistlib.dumps(info))
    with pytest.raises(SystemExit, match="expected one Alternate Viewer"):
        check(app)

    reader["LSHandlerRank"] = "Alternate"
    info["UTExportedTypeDeclarations"] = [{"UTTypeIdentifier": work_type}]
    info_path.write_bytes(plistlib.dumps(info))
    with pytest.raises(SystemExit, match="must not export UTIs owned by KDNA Reader"):
        check(app)

    info["UTExportedTypeDeclarations"] = [{"UTTypeIdentifier": reader_type}]
    info_path.write_bytes(plistlib.dumps(info))
    with pytest.raises(SystemExit, match="must not export UTIs owned by KDNA Reader"):
        check(app)


def _package(root: Path, name: str, version: str = "1.0.0") -> Path:
    target = root / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "package.json").write_text(
        json.dumps({"name": name, "version": version}), encoding="utf-8"
    )
    return target


def _layout_fixture(root: Path, layout: str) -> tuple[Path, Path]:
    if layout == "hoisted":
        node_modules = root / "node_modules"
        cli = _package(node_modules, "@aikdna/kdna-cli")
        _package(node_modules, "@aikdna/kdna-core")
        _package(node_modules, "@aikdna/kdna-read")
        _package(node_modules, "ajv")
        return cli, node_modules
    cli = root / "cli"
    node_modules = cli / "node_modules"
    _package(node_modules, "@aikdna/kdna-core")
    _package(node_modules, "@aikdna/kdna-read")
    _package(node_modules, "ajv")
    return cli, node_modules


@pytest.mark.parametrize("layout", ["hoisted", "nested"])
def test_resolve_node_modules_root_for_both_npm_layouts(tmp_path, layout):
    cli, expected = _layout_fixture(tmp_path, layout)
    assert stage_path(cli) == expected.resolve()


def stage_path(cli: Path) -> Path:
    return Path(stage._resolve_node_modules_root(cli)).resolve()


def test_explicit_node_modules_root_is_honoured(tmp_path):
    cli, expected = _layout_fixture(tmp_path, "hoisted")
    explicit = tmp_path / "elsewhere"
    _package(explicit, "@aikdna/kdna-core")
    _package(explicit, "@aikdna/kdna-read")
    assert stage._resolve_node_modules_root(cli, explicit) == explicit.resolve()


def test_explicit_node_modules_root_without_core_read_fails(tmp_path):
    cli, _ = _layout_fixture(tmp_path, "hoisted")
    with pytest.raises(SystemExit) as exc:
        stage._resolve_node_modules_root(cli, tmp_path / "empty")
    assert "--node-modules-root" in str(exc.value)


def _actual() -> dict:
    return {
        "node_version": "v22.23.5",
        "node_sha256": "sha256:" + "a" * 64,
        "cli_version": stage.EXPECTED[0],
        "core_version": stage.EXPECTED[1],
        "read_version": stage.EXPECTED[2],
        "source_cli_tree_sha256": "sha256:" + "3" * 64,
        "source_core_tree_sha256": "sha256:" + "4" * 64,
        "source_read_tree_sha256": "sha256:" + "5" * 64,
        "cli_tree_sha256": "sha256:" + "b" * 64,
        "core_tree_sha256": "sha256:" + "c" * 64,
        "read_tree_sha256": "sha256:" + "d" * 64,
        "dependencies_tree_sha256": "sha256:" + "e" * 64,
        "cli_manifest_sha256": "sha256:" + "f" * 64,
        "core_manifest_sha256": "sha256:" + "0" * 64,
        "read_manifest_sha256": "sha256:" + "1" * 64,
        "binding_sha256": "sha256:" + "2" * 64,
    }


def test_stage_pins_match_the_desktop_runtime_binding():
    from coworker.tools import kdna_native

    expected = (kdna_native.CLI_VERSION, kdna_native.CORE_VERSION, kdna_native.READ_VERSION)
    assert stage.EXPECTED == expected
    targets = json.loads(stage.DEFAULT_PINS.read_text(encoding="utf-8"))["targets"]
    for pins in targets.values():
        assert (pins["cli_version"], pins["core_version"], pins["read_version"]) == expected


@pytest.mark.parametrize(
    "field",
    [
        "node_sha256", "source_cli_tree_sha256", "source_core_tree_sha256",
        "source_read_tree_sha256", "cli_tree_sha256", "core_tree_sha256",
        "read_tree_sha256", "dependencies_tree_sha256",
        "cli_manifest_sha256", "core_manifest_sha256",
        "read_manifest_sha256", "binding_sha256",
    ],
)
def test_pin_mismatch_fails_closed(field):
    actual = _actual()
    pins = dict(actual)
    pins[field] = "sha256:" + "9" * 64
    with pytest.raises(SystemExit) as exc:
        stage._verify_pins(pins, actual)
    assert "KDNA_NATIVE_PIN_MISMATCH" in str(exc.value)
    assert field in str(exc.value)


def test_missing_pin_field_fails_closed():
    actual = _actual()
    pins = dict(actual)
    pins.pop("core_tree_sha256")
    with pytest.raises(SystemExit) as exc:
        stage._verify_pins(pins, actual)
    assert "KDNA_NATIVE_PIN_MISMATCH" in str(exc.value)


def test_protection_host_ships_with_a_commonjs_marker():
    """A packaged host under a parent "type": "module" manifest must still load."""
    marker = REPO / "coworker" / "tools" / "package.json"
    assert json.loads(marker.read_text(encoding="utf-8")) == {"type": "commonjs"}
    spec = (REPO / "packaging" / "kdna-work-server.spec").read_text(encoding="utf-8")
    assert "../coworker/tools/kdna_protection_host.js" in spec
    assert "../coworker/tools/package.json" in spec


def test_tree_hash_changes_with_content_and_is_stable_across_copy(tmp_path):
    one = tmp_path / "one"
    one.mkdir()
    (one / "a.txt").write_text("alpha", encoding="utf-8")
    (one / "sub").mkdir()
    (one / "sub" / "b.txt").write_text("beta", encoding="utf-8")
    first = stage._tree_sha256(one)
    two = tmp_path / "two"
    (two / "sub").mkdir(parents=True)
    (two / "sub" / "b.txt").write_text("beta", encoding="utf-8")
    (two / "a.txt").write_text("alpha", encoding="utf-8")
    assert stage._tree_sha256(two) == first
    (two / "a.txt").write_text("changed", encoding="utf-8")
    assert stage._tree_sha256(two) != first


NODE_ENTITLEMENTS = REPO / "surfaces" / "gui" / "src-tauri" / "node-entitlements.plist"
APP_ENTITLEMENTS = REPO / "surfaces" / "gui" / "src-tauri" / "entitlements.plist"
BUILD_SCRIPTS = (REPO.parent / "scripts" / "build_dmg.sh", REPO / "packaging" / "build_dmg.sh")


def test_the_bundled_node_has_its_own_jit_entitlement():
    """Hardened runtime without allow-jit makes V8 die before any KDNA call.

    The app-level entitlements are deliberately NOT reused: they carry the
    microphone grant and no JIT, which is exactly the combination that made the
    Developer-ID build unable to run its bundled node.
    """
    text = NODE_ENTITLEMENTS.read_text(encoding="utf-8")
    assert "com.apple.security.cs.allow-jit" in text
    assert "com.apple.security.cs.allow-unsigned-executable-memory" in text
    assert "com.apple.security.cs.disable-library-validation" in text
    assert "allow-jit" not in APP_ENTITLEMENTS.read_text(encoding="utf-8")


@pytest.mark.parametrize("script", BUILD_SCRIPTS, ids=lambda path: path.name)
def test_build_scripts_sign_the_bundled_node_with_that_entitlement(script):
    text = script.read_text(encoding="utf-8")
    assert "*/kdna-native/bin/node)" in text, script
    assert "node-entitlements.plist" in text, script
    # A wrong signature must fail the build, not ship: the signed binary is
    # started once right after signing.
    assert "'process.exit(0)'" in text, script


@pytest.mark.parametrize("script", BUILD_SCRIPTS, ids=lambda path: str(path.relative_to(REPO.parent)))
def test_macos_build_stops_before_any_toolchain_work_if_the_runtime_is_missing(script):
    result = subprocess.run(
        ["/bin/bash", str(script)], env={"PATH": "/usr/bin:/bin"},
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode != 0
    assert "KDNA_NATIVE_BUNDLE_REQUIRED" in result.stderr


@pytest.mark.parametrize("script", BUILD_SCRIPTS, ids=lambda path: str(path.relative_to(REPO.parent)))
@pytest.mark.parametrize("explicit_argument", [False, True], ids=["environment", "argument"])
def test_macos_build_rejects_a_forged_stage_before_tools_or_signing(tmp_path, script, explicit_argument):
    root = REPO.parent
    packaging = REPO / "packaging"
    for source in (script, packaging / "stage_kdna_native.py"):
        dest = tmp_path / source.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
    venv = tmp_path if script == BUILD_SCRIPTS[0] else tmp_path / "kdna-work"
    python = venv / ".venv" / "bin" / ("python3" if script == BUILD_SCRIPTS[0] else "python")
    python.parent.mkdir(parents=True)
    python.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-c" ]; then\n'
        '  echo "dependency probe ran before native bundle validation" >&2\n'
        "  exit 91\n"
        "fi\n"
        f'exec {shlex.quote(sys.executable)} "$@"\n',
        encoding="utf-8",
    )
    python.chmod(0o755)
    bundle = tmp_path / "forged"
    bundle.mkdir()
    (bundle / "manifest.json").write_text('{"pins_verified": true}', encoding="utf-8")

    command = ["/bin/bash", str(tmp_path / script.relative_to(root))]
    environment = {"PATH": "/usr/bin:/bin"}
    if explicit_argument:
        command.extend(["--native-bundle", str(bundle)])
    else:
        environment["COWORKER_KDNA_NATIVE_BUNDLE"] = str(bundle)
    result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0
    assert "KDNA_NATIVE_BUNDLE_INVALID" in result.stderr


class _CollectionStarted(Exception):
    """The spec passed its runtime check and would start collecting modules."""


def _run_spec(monkeypatch):
    def collect_all(_name):
        raise _CollectionStarted

    hooks = SimpleNamespace(collect_all=collect_all, collect_submodules=None, copy_metadata=None)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    packaging = REPO / "packaging"
    runpy.run_path(str(packaging / "kdna-work-server.spec"), init_globals={"SPECPATH": str(packaging)})


def test_release_spec_rejects_a_missing_runtime(monkeypatch):
    monkeypatch.setenv("COWORKER_KDNA_NATIVE_REQUIRED", "1")
    monkeypatch.delenv("COWORKER_KDNA_NATIVE_BUNDLE", raising=False)
    with pytest.raises(SystemExit, match="KDNA_NATIVE_BUNDLE_REQUIRED"):
        _run_spec(monkeypatch)


def test_release_spec_rejects_a_bundle_with_a_forged_receipt(tmp_path, monkeypatch):
    node = tmp_path / "bin" / "node"
    node.parent.mkdir()
    node.write_text("invalid executable", encoding="utf-8")
    (tmp_path / "manifest.json").write_text('{"pins_verified": true}', encoding="utf-8")
    monkeypatch.setenv("COWORKER_KDNA_NATIVE_REQUIRED", "1")
    monkeypatch.setenv("COWORKER_KDNA_NATIVE_BUNDLE", str(tmp_path))
    with pytest.raises(SystemExit, match="KDNA_NATIVE_BUNDLE_INVALID"):
        _run_spec(monkeypatch)


def test_direct_development_spec_still_allows_no_bundle(monkeypatch):
    for name in ("COWORKER_KDNA_NATIVE_REQUIRED", "COWORKER_KDNA_NATIVE_BUNDLE", "APPLE_SIGNING_IDENTITY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(_CollectionStarted):
        _run_spec(monkeypatch)


@pytest.fixture
def staged_bundle(tmp_path, monkeypatch):
    target = "darwin-arm64"
    monkeypatch.setattr(stage, "_target_id", lambda: target)
    bundle = tmp_path / "bundle"
    modules = bundle / "node_modules"
    for name, version in zip((stage.CLI_PACKAGE, stage.CORE_PACKAGE, stage.READ_PACKAGE), stage.EXPECTED):
        _package(modules, name, version)
    cli = modules / stage.CLI_PACKAGE
    (cli / "public-contract-binding.json").write_text("{}", encoding="utf-8")
    (cli / "src").mkdir()
    (cli / "src" / "cli.js").write_text("test-cli", encoding="utf-8")
    node_name = "node.exe" if os.name == "nt" else "node"
    node = bundle / "bin" / node_name
    node.parent.mkdir()
    node.write_text("test-node", encoding="utf-8")
    node.chmod(0o755)
    pins = _actual() | stage._actual_hashes(bundle, node_name, stage.EXPECTED, stage.EXPECTED_NODE_VERSION)
    pins["node_archive_sha256"] = "sha256:" + "5" * 64
    manifest = {
        "format": stage.BUNDLE_FORMAT, "target": target, "pins_format": stage.PINS_FORMAT,
        "pins_verified": True, "node_archive_verified": True, **pins,
    }
    (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    pin_file = tmp_path / "pins.json"
    pin_file.write_text(json.dumps({"format": stage.PINS_FORMAT, "targets": {target: pins}}), encoding="utf-8")
    return bundle, pin_file


def test_staged_verification_rechecks_packaged_code_not_only_the_manifest(staged_bundle):
    bundle, pins = staged_bundle
    assert stage.verify_bundle(bundle, pins) == bundle.resolve()

    (bundle / "node_modules" / stage.CLI_PACKAGE / "src" / "cli.js").write_text("changed", encoding="utf-8")
    with pytest.raises(SystemExit, match="KDNA_NATIVE_PIN_MISMATCH: cli_tree_sha256"):
        stage.verify_bundle(bundle, pins)


def test_staged_verification_rejects_an_unpinned_package_in_the_scope(staged_bundle):
    bundle, pins = staged_bundle
    _package(bundle / "node_modules", "@aikdna/shadow")
    with pytest.raises(SystemExit, match="KDNA_NATIVE_BUNDLE_INVALID: unexpected @aikdna package set"):
        stage.verify_bundle(bundle, pins)


@pytest.mark.skipif(os.name == "nt", reason="The final smoke runs on macOS")
def test_artifact_smoke_rejects_an_executable_with_the_wrong_node_version(tmp_path, monkeypatch, staged_bundle):
    reference, pins = staged_bundle
    runtime = tmp_path / "artifact"
    shutil.copytree(reference, runtime)
    node = runtime / "bin" / "node"
    node.write_text('#!/bin/sh\nprintf "v24.19.0\\n"\n', encoding="utf-8")
    verify_bundle = stage.verify_bundle
    monkeypatch.setattr(stage, "verify_bundle", lambda bundle: verify_bundle(bundle, pins))
    monkeypatch.setitem(sys.modules, "stage_kdna_native", stage)
    smoke = runpy.run_path(str(REPO / "packaging" / "smoke_kdna_native.py"))["smoke"]

    with pytest.raises(SystemExit, match=r"packaged Node version.+v24\.19\.0"):
        smoke(runtime, reference)


def test_app_deployment_floor_covers_the_shell_and_all_macos_slices(tmp_path, monkeypatch):
    app = tmp_path / "Work.app"
    contents = app / "Contents"
    shell = contents / "MacOS/work"
    sidecar = contents / "Resources/sidecar/bin/node"
    for binary in (shell, sidecar):
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"\xcf\xfa\xed\xfe")
    info = contents / "Info.plist"
    modern = "Load command 11\n      cmd LC_BUILD_VERSION\n platform MACOS\n    minos 13.5\n"
    legacy = "Load command 3\n      cmd LC_VERSION_MIN_MACOSX\n  version 11.0\n"
    other_platform = "Load command 6\n      cmd LC_BUILD_VERSION\n platform IOS\n    minos 18.0\n"
    monkeypatch.setitem(sys.modules, "stage_kdna_native", stage)
    check = runpy.run_path(str(REPO / "packaging" / "smoke_kdna_native.py"))["check_macos_deployment"]

    def vtool(command, **_kwargs):
        assert command[:3] == ["/usr/bin/xcrun", "vtool", "-show-build"]
        output = legacy if command[-1] == str(shell) else legacy + modern + other_platform
        return subprocess.CompletedProcess(command, 0, stdout=output)

    monkeypatch.setattr(subprocess, "run", vtool)
    info.write_bytes(plistlib.dumps({"CFBundleExecutable": "work", "LSMinimumSystemVersion": "12.0"}))
    with pytest.raises(SystemExit, match=r"node requires macOS 13\.5; Info.plist declares 12\.0"):
        check(app)
    info.write_bytes(plistlib.dumps({"CFBundleExecutable": "work", "LSMinimumSystemVersion": "13.5"}))
    check(app)


def test_stage_copies_cli_schema_required_by_draft_js(tmp_path):
    cli, node_modules = _layout_fixture(tmp_path, "hoisted")
    (cli / "src").mkdir()
    (cli / "src" / "cli.js").write_text("console.log('ok')", encoding="utf-8")
    (cli / "schema").mkdir()
    (cli / "schema" / "quality-contract.json").write_text('{"id":"kdna.quality-contract/1"}', encoding="utf-8")
    (cli / "public-contract-binding.json").write_text("{}", encoding="utf-8")
    node = tmp_path / "node"
    node.write_text("", encoding="utf-8")
    node.chmod(0o755)
    out = tmp_path / "staged"
    stage._stage(cli, node_modules, node, out)
    staged_schema = out / "node_modules" / "@aikdna" / "kdna-cli" / "schema" / "quality-contract.json"
    assert staged_schema.is_file()
    assert json.loads(staged_schema.read_text(encoding="utf-8"))["id"] == "kdna.quality-contract/1"
