"""F0 native KDNA adapter tests.

Unit tests use a fake package tree and a fake CLI script; they verify the fixed
entry, version gate, four-channel projection, output ceiling, session handle
reuse, and create/source argument pass-through.

Integration tests use an installed, pinned CLI and local assets. The release
comparison uses ``KDNA_NATIVE_PUBLISHED_EXAMPLE_DIR`` for the public .kdna
files and checksum sidecars, ``KDNA_NATIVE_LEGACY_CLI_JS`` for the previous
CLI, and ``KDNA_NATIVE_LEGACY_ASSET`` for the October Work asset. Other native
smokes use ``KDNA_NATIVE_EXAMPLE_DIR`` and ``KDNA_NATIVE_SMOKE=1``.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any, Callable

import pytest

from coworker.tools import kdna_native

FAKE_SCRIPT = r"""
const fs = require('fs');
const path = require('path');
const readline = require('readline');
const scenario = JSON.parse(fs.readFileSync(path.join(__dirname, 'scenario.json'), 'utf8'));
const argv = process.argv.slice(2);
const cmd = argv[0];
function emit(obj, code) {
  process.stdout.write(JSON.stringify(obj));
  process.exit(code || 0);
}
function line(obj) { process.stdout.write(JSON.stringify(obj) + '\n'); }
if (cmd === 'read' && argv.includes('--session')) {
  const rl = readline.createInterface({ input: process.stdin });
  rl.on('line', raw => {
    const request = JSON.parse(raw);
    if (request.mode === 'exact_selection') {
      line(scenario.session.exact);
    } else if (request.mode === 'expand') {
      const expected = scenario.session.exact.envelope.content.expansion_handles[0];
      if (JSON.stringify(request.handle) !== JSON.stringify(expected)) {
        line({ channel: 'no_body_control', control: { code: 'BAD_HANDLE', semantic_cause: 'BAD_HANDLE', body_bytes: 0 } });
        process.exit(1);
      }
      line(scenario.session.expand);
      process.exit(0);
    }
  });
} else if (cmd === 'read') {
  fs.writeFileSync(path.join(__dirname, 'argv.json'), JSON.stringify(argv));
  if (argv.includes('--batch-json') && argv[argv.indexOf('--batch-json') + 1] === '-') {
    const stdinData = fs.readFileSync(0, 'utf8');
    fs.writeFileSync(path.join(__dirname, 'stdin.txt'), stdinData);
  }
  emit(scenario.read, scenario.read_exit || 0);
} else {
  fs.writeFileSync(path.join(__dirname, 'argv.json'), JSON.stringify(argv));
  emit(scenario[cmd] || { status: cmd }, 0);
}
"""


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _fake_install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    cli_version: str = kdna_native.CLI_VERSION,
    core_version: str = kdna_native.CORE_VERSION,
    read_version: str = kdna_native.READ_VERSION,
    write_contract_binding: bool = True,
) -> tuple[Path, Path, Callable[[dict[str, Any]], None]]:
    node_modules = tmp_path / "install" / "node_modules"
    packages = node_modules / "@aikdna"
    cli_dir = packages / "kdna-cli"
    src = cli_dir / "src"
    src.mkdir(parents=True)
    (src / "cli.js").write_text(FAKE_SCRIPT, encoding="utf-8")
    _write_json(cli_dir / "package.json", {"name": kdna_native.CLI_PACKAGE, "version": cli_version})
    _write_json(packages / "kdna-core" / "package.json", {"name": kdna_native.CORE_PACKAGE, "version": core_version})
    _write_json(packages / "kdna-read" / "package.json", {"name": kdna_native.READ_PACKAGE, "version": read_version})
    if (
        write_contract_binding
        and kdna_native.is_compatible_semver(cli_version, kdna_native.MIN_COMPAT_CLI_VERSION)
        and kdna_native.is_compatible_semver(core_version, kdna_native.MIN_COMPAT_CORE_VERSION)
        and kdna_native.is_compatible_semver(read_version, kdna_native.MIN_COMPAT_READ_VERSION)
    ):
        _write_contract_binding(
            cli_dir,
            cli_version=cli_version,
            core_version=core_version,
            read_version=read_version,
        )
    monkeypatch.setenv(kdna_native.ENV_CLI_JS, str(src / "cli.js"))

    def scenario(value: dict[str, Any]) -> None:
        _write_json(src / "scenario.json", value)

    return src / "cli.js", src, scenario


def _envelope(status: str = "ready", **overrides: Any) -> dict[str, Any]:
    envelope = {
        "status": status,
        "contract": {"id": "test"},
        "tuple": {"container": "0.6.0", "read": "test-read"},
        "asset": {"asset_id": "asset:test", "asset_version": "1.0.0"},
        "snapshot_id": "section-snapshot:test",
        "budget": {"limit_bytes": 1000, "required_bytes": "0000000000000010", "actual_bytes": "0000000000000010"},
        "diagnostics": [],
        "states": {"core": "valid"},
        "receipt": {"receipt_id": "receipt:test", "delivery": "delivered"},
        "content": {
            "catalog": [{"judgment_id": "j:test", "focus": "test"}],
            "selected": {"asset_id": "asset:test", "asset_version": "1.0.0", "judgment_ids": ["j:test"]},
            "expansion_handles": [{"handle_id": "retained-handle:test", "binding_kind": "retained_section_snapshot"}],
        },
    }
    envelope.update(overrides)
    return envelope


def _channel(channel: str, payload: dict[str, Any]) -> dict[str, Any]:
    result = {
        "channel": channel,
        "envelope": None,
        "admission_rejection": None,
        "control": None,
        "transport_failure": None,
    }
    key = "envelope" if channel == "read_envelope" else "control" if channel == "no_body_control" else channel
    result[key] = payload
    return result


def test_resolve_exact_trio(tmp_path, monkeypatch):
    cli_js, _, _ = _fake_install(tmp_path, monkeypatch)
    binding = kdna_native.resolve_cli()
    assert binding["js"] == str(cli_js)
    assert (binding["cli_version"], binding["core_version"], binding["read_version"]) == (
        "0.50.0",
        "0.39.3",
        "0.16.0",
    )
    assert binding["max_judgment_ids"] is None


def test_resolve_rejects_version_drift(tmp_path, monkeypatch):
    _fake_install(tmp_path, monkeypatch, core_version="0.37.9")
    result = kdna_native.status()
    assert result["ok"] is False
    assert result["error"] == "KDNA_CLI_VERSION_MISMATCH"
    assert result["detail"]["package"] == "@aikdna/kdna-core"


def test_resolve_checks_the_nested_companion_loaded_by_node(tmp_path, monkeypatch):
    cli_js, _, _ = _fake_install(tmp_path, monkeypatch)
    nested_manifest = cli_js.parent.parent / "node_modules" / kdna_native.CORE_PACKAGE / "package.json"
    _write_json(nested_manifest, {"name": kdna_native.CORE_PACKAGE, "version": "0.37.9"})
    result = kdna_native.status()
    assert result["error"] == "KDNA_CLI_VERSION_MISMATCH"
    assert result["detail"]["path"] == str(nested_manifest)


@pytest.mark.parametrize(
    "cli,core,read,max_ids",
    [
        ("0.43.2", "0.37.9", "0.13.3", 1),
        ("0.46.0", "0.37.11", "0.13.5", None),
        ("0.47.1", "0.37.12", "0.13.6", None),
        ("0.47.2", "0.37.13", "0.13.7", None),
        ("0.47.5", "0.37.15", "0.13.9", None),
        ("0.47.7", "0.37.16", "0.13.10", None),
        ("0.47.8", "0.37.17", "0.13.11", None),
        ("0.47.9", "0.37.17", "0.13.11", None),
        ("0.47.10", "0.37.17", "0.13.11", None),
        ("0.47.11", "0.37.17", "0.13.11", None),
    ],
)
def test_previous_cli_versions_require_an_explicit_binding(tmp_path, monkeypatch, cli, core, read, max_ids):
    cli_js, _, _ = _fake_install(tmp_path, monkeypatch, cli_version=cli, core_version=core, read_version=read)
    binding = kdna_native.resolve_cli()
    assert binding["cli_version"] == cli
    assert binding["max_judgment_ids"] == max_ids

    monkeypatch.delenv(kdna_native.ENV_CLI_JS)
    monkeypatch.setattr(kdna_native, "DEFAULT_CLI_JS", cli_js)
    result = kdna_native.status()
    assert result["ok"] is False
    assert result["error"] == "KDNA_CLI_VERSION_MISMATCH"
    assert result["detail"]["expected"] == "0.50.0"


def _write_contract_binding(
    cli_dir: Path,
    *,
    cli_version: str,
    core_version: str,
    read_version: str,
    container: str = kdna_native.REQUIRED_CONTAINER_VERSION,
    read_contract: str = kdna_native.REQUIRED_READ_CONTRACT,
) -> Path:
    path = cli_dir / "public-contract-binding.json"
    _write_json(
        path,
        {
            "format": "kdna.consumer-exact-binding/1",
            "implementation": {"name": kdna_native.CLI_PACKAGE, "version": cli_version},
            "tuple": {"container": container, "read": read_contract},
            "accepted_core": {"version": core_version},
            "accepted_read": {"version": read_version},
        },
    )
    return path


@pytest.mark.parametrize(
    "cli,core,read",
    [
        ("0.49.3", "0.39.3", "0.15.3"),
        ("0.50.1", "0.39.3", "0.16.0"),
        ("0.50.0", "0.40.0", "0.16.0"),
        ("0.52.1", "0.41.0", "0.17.2"),
    ],
)
def test_env_cli_allows_compatible_minor_and_patch_updates_while_bundled_stays_pinned(
    tmp_path, monkeypatch, cli, core, read
):
    cli_js, _, _ = _fake_install(
        tmp_path,
        monkeypatch,
        cli_version=cli,
        core_version=core,
        read_version=read,
    )
    _write_contract_binding(
        cli_js.parent.parent,
        cli_version=cli,
        core_version=core,
        read_version=read,
    )
    binding = kdna_native.resolve_cli()
    assert binding["source"] == "env"
    assert (binding["cli_version"], binding["core_version"], binding["read_version"]) == (
        cli,
        core,
        read,
    )
    assert binding["max_judgment_ids"] is None

    # Bundled/app-private resolution MUST stay locked to exact pinned versions.
    monkeypatch.delenv(kdna_native.ENV_CLI_JS)
    monkeypatch.setattr(kdna_native, "DEFAULT_CLI_JS", cli_js)
    result = kdna_native.status()
    assert result["ok"] is False
    assert result["error"] == "KDNA_CLI_VERSION_MISMATCH"
    expected_pinned = (
        kdna_native.CORE_VERSION if cli == kdna_native.CLI_VERSION else kdna_native.CLI_VERSION
    )
    assert result["detail"]["expected"] == expected_pinned


@pytest.mark.parametrize(
    "cli,core,read,bad_pkg",
    [
        ("1.0.0", "0.39.0", "0.15.0", "@aikdna/kdna-cli"),
        ("1.49.0", "0.39.0", "0.15.0", "@aikdna/kdna-cli"),
        ("0.48.9", "0.39.0", "0.15.0", "@aikdna/kdna-cli"),
        ("0.47.6", "0.39.0", "0.15.0", "@aikdna/kdna-cli"),
        ("0.49.0-rc.1", "0.39.0", "0.15.0", "@aikdna/kdna-cli"),
        ("0.50.0-alpha.1", "0.39.3", "0.16.0", "@aikdna/kdna-cli"),
        ("0.49.0", "1.39.0", "0.15.0", "@aikdna/kdna-core"),
        ("0.49.0", "0.38.1", "0.15.0", "@aikdna/kdna-core"),
        ("0.50.0", "0.39.0", "1.16.0", "@aikdna/kdna-read"),
        ("0.49.0", "0.39.0", "0.14.1", "@aikdna/kdna-read"),
    ],
)
def test_env_cli_rejects_out_of_range_or_prerelease_versions(tmp_path, monkeypatch, cli, core, read, bad_pkg):
    _fake_install(tmp_path, monkeypatch, cli_version=cli, core_version=core, read_version=read)
    result = kdna_native.status()
    assert result["ok"] is False
    assert result["error"] == "KDNA_CLI_VERSION_MISMATCH"
    assert result["detail"]["package"] == bad_pkg


def test_env_cli_050_enforces_contract_tuple_gate(tmp_path, monkeypatch):
    """0.50.0 / 0.16.0 passes SemVer compatibility, while wrong container or read contract fails closed."""
    cli_js, _, _ = _fake_install(
        tmp_path,
        monkeypatch,
        cli_version="0.50.0",
        core_version="0.39.3",
        read_version="0.16.0",
    )
    cli_dir = cli_js.parent.parent

    # Breaking container version 0.7.0 fails closed even though CLI semver >= 0.49.0.
    _write_contract_binding(
        cli_dir, cli_version="0.50.0", core_version="0.39.3", read_version="0.16.0", container="0.7.0"
    )
    assert kdna_native.status()["error"] == "KDNA_CLI_VERSION_MISMATCH"

    # Breaking read contract fails closed.
    _write_contract_binding(
        cli_dir,
        cli_version="0.50.0",
        core_version="0.39.3",
        read_version="0.16.0",
        read_contract="kdna.read/0.8.0-breaking",
    )
    assert kdna_native.status()["error"] == "KDNA_CLI_VERSION_MISMATCH"

    # Matching Container 0.6.0 + kdna.read/0.7.0-candidate passes.
    _write_contract_binding(
        cli_dir, cli_version="0.50.0", core_version="0.39.3", read_version="0.16.0"
    )
    resolved = kdna_native.resolve_cli()
    assert (resolved["cli_version"], resolved["core_version"], resolved["read_version"]) == (
        "0.50.0",
        "0.39.3",
        "0.16.0",
    )


@pytest.mark.parametrize(
    "cli,core,read",
    [
        ("0.49.2", "0.39.2", "0.15.2"),
        ("0.50.0", "0.39.3", "0.16.0"),
    ],
)
def test_env_cli_missing_public_contract_binding_fails_closed(tmp_path, monkeypatch, cli, core, read):
    """P1-11: External COWORKER_KDNA_CLI_JS on SemVer >= MIN_COMPAT_* MUST fail closed
    with KDNA_CLI_CONTRACT_MISMATCH when public-contract-binding.json is absent."""
    _fake_install(
        tmp_path,
        monkeypatch,
        cli_version=cli,
        core_version=core,
        read_version=read,
        write_contract_binding=False,
    )
    result = kdna_native.status()
    assert result["ok"] is False
    assert result["error"] == "KDNA_CLI_CONTRACT_MISMATCH"


def test_read_batch_refuses_symlinks_oversized_files_and_hashes_streaming(tmp_path, monkeypatch):
    """P0-5: read_batch rejects symlinks, non-.kdna/non-regular files, and >16 MiB assets,
    and computes artifact_digest using streaming _file_sha256 without Path.read_bytes()."""
    ws = tmp_path / "ws"
    ws.mkdir()
    real_a = ws / "a.kdna"
    real_b = ws / "b.kdna"
    real_a.write_bytes(b"synthetic-kdna-alpha-payload")
    real_b.write_bytes(b"synthetic-kdna-beta-payload")

    _, cli_src, scenario = _fake_install(
        tmp_path / "cli50",
        monkeypatch,
        cli_version="0.50.0",
        core_version="0.39.3",
        read_version="0.16.0",
    )
    scenario(
        {
            "read": {
                "multi_asset": "kdna.read.multi-selection/1",
                "wire": "kdna.read.wire/2",
                "status": "ready",
                "asset_count": 2,
                "assets": [{"asset_id": "asset:a"}, {"asset_id": "asset:b"}],
            },
            "read_exit": 0,
        }
    )

    # 1. Direct symlink to a file is refused before CLI invocation.
    sym_file = ws / "link.kdna"
    sym_file.symlink_to(real_a)
    res_sym = kdna_native.read_batch(
        [
            {"asset": "link.kdna", "judgment_ids": ["j:1"]},
            {"asset": "b.kdna", "judgment_ids": ["j:2"]},
        ],
        workspace=str(ws),
    )
    assert res_sym["ok"] is False
    assert res_sym["error"] == "KDNA_PATH_SYMLINK_REFUSED"
    assert not (cli_src / "argv.json").exists()

    # 2. Relative path traversing a symlinked directory is also refused.
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.kdna").write_bytes(b"secret")
    (ws / "sublink").symlink_to(outside)
    res_dir_sym = kdna_native.read_batch(
        [
            {"asset": "sublink/secret.kdna", "judgment_ids": ["j:1"]},
            {"asset": "b.kdna", "judgment_ids": ["j:2"]},
        ],
        workspace=str(ws),
    )
    assert res_dir_sym["ok"] is False
    assert res_dir_sym["error"] == "KDNA_PATH_SYMLINK_REFUSED"
    assert not (cli_src / "argv.json").exists()

    # 2b. Absolute path traversing a symlinked parent directory is ALSO refused (P0-5).
    res_abs_dir_sym = kdna_native.read_batch(
        [
            {"asset": str(ws / "sublink" / "secret.kdna"), "judgment_ids": ["j:1"]},
            {"asset": str(real_b), "judgment_ids": ["j:2"]},
        ],
        workspace=None,
    )
    assert res_abs_dir_sym["ok"] is False
    assert res_abs_dir_sym["error"] == "KDNA_PATH_SYMLINK_REFUSED"
    assert not (cli_src / "argv.json").exists()

    # 2c. Relative path with workspace=None traversing a symlinked parent directory is ALSO refused (P0-5).
    monkeypatch.chdir(ws)
    res_cwd_dir_sym = kdna_native.read_batch(
        [
            {"asset": "sublink/secret.kdna", "judgment_ids": ["j:1"]},
            {"asset": "b.kdna", "judgment_ids": ["j:2"]},
        ],
        workspace=None,
    )
    assert res_cwd_dir_sym["ok"] is False
    assert res_cwd_dir_sym["error"] == "KDNA_PATH_SYMLINK_REFUSED"
    assert not (cli_src / "argv.json").exists()

    # 2d. On macOS, verified system symlink `/tmp -> private/tmp` is exempted while real symlinks inside `/tmp` are refused.
    if os.uname().sysname == "Darwin":
        import uuid
        tmp_probe = Path("/tmp") / f"kdna-batch-syslink-{uuid.uuid4().hex}.kdna"
        try:
            tmp_probe.write_bytes(b"darwin-tmp-ok")
            res_tmp_ok = kdna_native.read_batch(
                [
                    {"asset": str(tmp_probe), "judgment_ids": ["j:1"]},
                    {"asset": str(real_b), "judgment_ids": ["j:2"]},
                ],
                workspace=None,
            )
            assert res_tmp_ok["ok"] is True, res_tmp_ok
        finally:
            tmp_probe.unlink(missing_ok=True)
            (cli_src / "argv.json").unlink(missing_ok=True)

    # 3. Non-.kdna extension is refused.
    plain_txt = ws / "notes.txt"
    plain_txt.write_text("plain", encoding="utf-8")
    res_ext = kdna_native.read_batch(
        [
            {"asset": "notes.txt", "judgment_ids": ["j:1"]},
            {"asset": "b.kdna", "judgment_ids": ["j:2"]},
        ],
        workspace=str(ws),
    )
    assert res_ext["ok"] is False
    assert res_ext["error"] == "KDNA_PATH_INVALID"

    # 4. File over 16 MiB (sparse file, zero RAM/disk allocation) is refused with KDNA_ASSET_TOO_LARGE.
    huge = ws / "huge.kdna"
    with huge.open("wb") as fh:
        fh.truncate(kdna_native.MAX_ASSET_FILE_BYTES + 1)
    res_huge = kdna_native.read_batch(
        [
            {"asset": "huge.kdna", "judgment_ids": ["j:1"]},
            {"asset": "b.kdna", "judgment_ids": ["j:2"]},
        ],
        workspace=str(ws),
    )
    assert res_huge["ok"] is False
    assert res_huge["error"] == "KDNA_ASSET_TOO_LARGE"
    assert res_huge["limit_bytes"] == kdna_native.MAX_ASSET_FILE_BYTES
    assert not (cli_src / "argv.json").exists()

    # 5. Valid regular <= 16 MiB .kdna files compute exact streaming SHA-256 without Path.read_bytes().
    expected_a = "sha256:" + hashlib.sha256(b"synthetic-kdna-alpha-payload").hexdigest()
    expected_b = "sha256:" + hashlib.sha256(b"synthetic-kdna-beta-payload").hexdigest()

    def forbidden_read_bytes(self):
        raise AssertionError("read_batch must use streaming _file_sha256, never Path.read_bytes()")

    monkeypatch.setattr(Path, "read_bytes", forbidden_read_bytes)
    res_ok = kdna_native.read_batch(
        [
            {"asset": "a.kdna", "judgment_ids": ["j:1"]},
            {"asset": "b.kdna", "section": "sec-2"},
        ],
        workspace=str(ws),
    )
    assert res_ok["ok"] is True, res_ok
    parsed_stdin = json.loads((cli_src / "stdin.txt").read_text(encoding="utf-8"))
    assert parsed_stdin["selections"][0]["artifact_digest"] == expected_a
    assert parsed_stdin["selections"][1]["artifact_digest"] == expected_b


def test_env_cli_verifies_public_contract_binding_when_present(tmp_path, monkeypatch):
    cli_js, _, _ = _fake_install(
        tmp_path,
        monkeypatch,
        cli_version="0.49.3",
        core_version="0.39.2",
        read_version="0.15.2",
    )
    cli_dir = cli_js.parent.parent

    # Mismatched accepted_core version fails closed.
    _write_contract_binding(cli_dir, cli_version="0.49.3", core_version="0.39.0", read_version="0.15.2")
    mismatch = kdna_native.status()
    assert mismatch["ok"] is False
    assert mismatch["error"] == "KDNA_CLI_VERSION_MISMATCH"

    # Wrong container tuple fails closed.
    _write_contract_binding(
        cli_dir, cli_version="0.49.3", core_version="0.39.2", read_version="0.15.2", container="0.5.0"
    )
    wrong_container = kdna_native.status()
    assert wrong_container["ok"] is False
    assert wrong_container["error"] == "KDNA_CLI_VERSION_MISMATCH"

    # Matching contract binding passes.
    _write_contract_binding(cli_dir, cli_version="0.49.3", core_version="0.39.2", read_version="0.15.2")
    binding = kdna_native.resolve_cli()
    assert binding["cli_version"] == "0.49.3"


def test_bundled_app_private_verifies_staged_manifest_sha256(tmp_path, monkeypatch):
    cli_js, _, _ = _fake_install(tmp_path, monkeypatch)
    monkeypatch.delenv(kdna_native.ENV_CLI_JS)
    monkeypatch.setattr(kdna_native, "DEFAULT_CLI_JS", cli_js)

    cli_dir = cli_js.parent.parent
    bundle_root = cli_dir.parent.parent.parent
    packages = cli_dir.parent
    binding_path = _write_contract_binding(
        cli_dir,
        cli_version=kdna_native.CLI_VERSION,
        core_version=kdna_native.CORE_VERSION,
        read_version=kdna_native.READ_VERSION,
    )

    def digest(path: Path) -> str:
        return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()

    manifest_path = bundle_root / "manifest.json"
    valid_manifest = {
        "format": "kdna-work.native-bundle/1",
        "pins_format": "kdna-work.native-pins/1",
        "pins_verified": True,
        "cli_version": kdna_native.CLI_VERSION,
        "core_version": kdna_native.CORE_VERSION,
        "read_version": kdna_native.READ_VERSION,
        "cli_manifest_sha256": digest(cli_dir / "package.json"),
        "core_manifest_sha256": digest(packages / "kdna-core" / "package.json"),
        "read_manifest_sha256": digest(packages / "kdna-read" / "package.json"),
        "binding_sha256": digest(binding_path),
    }
    _write_json(manifest_path, valid_manifest)

    # Valid staged bundle passes.
    binding = kdna_native.resolve_cli()
    assert binding["source"] == "app-private"
    assert binding["cli_version"] == kdna_native.CLI_VERSION

    # Tampering with a pinned manifest (same version string, altered bytes) fails closed.
    original_cli_pkg = (cli_dir / "package.json").read_bytes()
    (cli_dir / "package.json").write_bytes(original_cli_pkg + b"\n")
    tampered = kdna_native.status()
    assert tampered["ok"] is False
    assert tampered["error"] == "KDNA_CLI_INTEGRITY_MISMATCH"
    assert tampered["detail"]["field"] == "cli_manifest_sha256"
    (cli_dir / "package.json").write_bytes(original_cli_pkg)

    # Tampering with public-contract-binding.json fails closed.
    original_binding = binding_path.read_bytes()
    binding_path.write_bytes(original_binding + b" ")
    tampered_binding = kdna_native.status()
    assert tampered_binding["ok"] is False
    assert tampered_binding["error"] == "KDNA_CLI_INTEGRITY_MISMATCH"
    assert tampered_binding["detail"]["field"] == "binding_sha256"
    binding_path.write_bytes(original_binding)

    # Unverified stage manifest fails closed.
    _write_json(manifest_path, {**valid_manifest, "pins_verified": False})
    unverified = kdna_native.status()
    assert unverified["ok"] is False
    assert unverified["error"] == "KDNA_CLI_INTEGRITY_MISMATCH"

    # Frozen packaged build missing manifest.json fails closed.
    manifest_path.unlink()
    monkeypatch.setattr(kdna_native.sys, "frozen", True, raising=False)
    missing = kdna_native.status()
    assert missing["ok"] is False
    assert missing["error"] == "KDNA_CLI_INTEGRITY_MISMATCH"


def test_read_passes_multiple_judgment_flags(tmp_path, monkeypatch):
    _, cli_src, scenario = _fake_install(tmp_path, monkeypatch)
    selection = {"asset_id": "asset:test", "asset_version": "1.0.0", "judgment_ids": ["j:2", "j:1"]}
    scenario({"read": _channel("read_envelope", _envelope(content={"selected": selection}))})
    result = kdna_native.read("test.kdna", "exact_selection", selection=selection)
    assert result["ok"] is True
    assert result["selection"] == selection
    argv = json.loads((cli_src / "argv.json").read_text(encoding="utf-8"))
    assert argv[-4:] == ["--judgment-id", "j:2", "--judgment-id", "j:1"]


@pytest.mark.parametrize("judgment_ids", [["j:1,j:2"], ["j:1", "j:1"], ["j:1\x00"]])
def test_read_rejects_ambiguous_judgment_ids(tmp_path, monkeypatch, judgment_ids):
    _, cli_src, scenario = _fake_install(tmp_path, monkeypatch)
    scenario({"read": _channel("read_envelope", _envelope())})
    selection = {"asset_id": "asset:test", "asset_version": "1.0.0", "judgment_ids": judgment_ids}
    result = kdna_native.read("test.kdna", "exact_selection", selection=selection)
    assert result["ok"] is False
    assert result["error"] == "KDNA_READ_SELECTION_INVALID"
    assert not (cli_src / "argv.json").exists()


def test_read_keeps_multi_selection_rejection(tmp_path, monkeypatch):
    _, _, scenario = _fake_install(tmp_path, monkeypatch)
    selection = {"asset_id": "asset:test", "asset_version": "1.0.0", "judgment_ids": ["j:1", "j:missing"]}
    scenario({"read": {"status": "rejected", "code": "KDNA_JUDGMENT_ID_UNKNOWN",
                       "unknown_judgment_ids": ["j:missing"], "action_authorized": False}, "read_exit": 1})
    result = kdna_native.read("test.kdna", "exact_selection", selection=selection)
    assert result["ok"] is False
    assert result["kind"] == "read_rejection"
    assert result["error"] == "KDNA_JUDGMENT_ID_UNKNOWN"
    assert result["payload"]["unknown_judgment_ids"] == ["j:missing"]
    assert "envelope" not in result


def test_resolve_never_uses_path_or_npx(tmp_path, monkeypatch):
    marker = tmp_path / "path-cli-ran"
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_kdna = fake_bin / "kdna"
    fake_kdna.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    fake_kdna.chmod(fake_kdna.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    _fake_install(tmp_path, monkeypatch)
    _, _, scenario = _fake_install(tmp_path / "unused", monkeypatch)
    scenario({"read": _channel("read_envelope", _envelope()), "read_exit": 0})
    result = kdna_native.read("asset.kdna", "catalog", 1000)
    assert result["ok"] is True
    assert not marker.exists(), "the adapter must not invoke a PATH kdna"


def test_missing_explicit_entry_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv(kdna_native.ENV_CLI_JS, raising=False)
    monkeypatch.setattr(kdna_native, "DEFAULT_CLI_JS", tmp_path / "missing" / "cli.js")
    result = kdna_native.status()
    assert result["ok"] is False
    assert result["error"] == "KDNA_CLI_UNAVAILABLE"


def test_read_envelope_projection(tmp_path, monkeypatch):
    _, _, scenario = _fake_install(tmp_path, monkeypatch)
    scenario({"read": _channel("read_envelope", _envelope()), "read_exit": 0})
    result = kdna_native.read("asset.kdna", "catalog", 1000)
    assert result["ok"] is True
    assert result["kind"] == "read_envelope"
    assert result["channel"] == "read_envelope"
    assert result["status"] == "ready"
    assert result["tuple"]["container"] == "0.6.0"
    assert result["budget"]["required_bytes"] == "0000000000000010"
    assert result["expansion_handles"][0]["handle_id"] == "retained-handle:test"


def test_no_body_control_is_not_a_rejection(tmp_path, monkeypatch):
    _, _, scenario = _fake_install(tmp_path, monkeypatch)
    scenario(
        {
            "read": _channel(
                "no_body_control",
                {
                    "code": "READ_RESPONSE_BUDGET_TOO_SMALL",
                    "semantic_cause": "READ_BUDGET_INSUFFICIENT",
                    "correlation": {"state": "validated", "request_id": "r"},
                    "body_bytes": 0,
                },
            ),
            "read_exit": 1,
        }
    )
    result = kdna_native.read("asset.kdna", "exact_selection", 1, selection={
        "asset_id": "asset:test", "asset_version": "1.0.0", "judgment_ids": ["j:test"]
    })
    assert result["ok"] is False
    assert result["kind"] == "no_body_control"
    assert result["control_code"] == "READ_RESPONSE_BUDGET_TOO_SMALL"
    assert result["semantic_cause"] == "READ_BUDGET_INSUFFICIENT"
    assert result["body_bytes"] == 0
    assert "diagnostic" not in result


def test_read_rejection_keeps_its_own_shape(tmp_path, monkeypatch):
    _, _, scenario = _fake_install(tmp_path, monkeypatch)
    scenario(
        {
            "read": {
                "contract": {"id": "test"},
                "status": "rejected",
                "diagnostic": {"code": "READ_ASSET_MISMATCH", "stage": "selection"},
                "detail": "input_invalid",
                "body_bytes": 0,
            },
            "read_exit": 1,
        }
    )
    result = kdna_native.read("asset.kdna", "exact_selection", 1000, selection={
        "asset_id": "asset:wrong", "asset_version": "1.0.0", "judgment_ids": ["j:test"]
    })
    assert result["ok"] is False
    assert result["kind"] == "read_rejection"
    assert result["error"] == "READ_ASSET_MISMATCH"
    assert result["diagnostic"]["stage"] == "selection"
    assert "control" not in result


def test_admission_rejection_and_transport_failure(tmp_path, monkeypatch):
    _, _, scenario = _fake_install(tmp_path, monkeypatch)
    scenario(
        {
            "read": _channel(
                "admission_rejection",
                {"code": "READ_INPUT_INVALID", "diagnostic": {"reason": "unknown_field"}},
            ),
            "read_exit": 1,
        }
    )
    admission = kdna_native.read("asset.kdna", "catalog", 1000)
    assert admission["ok"] is False
    assert admission["kind"] == "admission_rejection"
    assert admission["admission_code"] == "READ_INPUT_INVALID"

    scenario(
        {
            "read": _channel(
                "transport_failure",
                {"code": "READ_TRANSPORT_FAILURE", "semantic_cause": "READ_CORE_CAPABILITY_UNAVAILABLE", "delivery": "not_confirmed"},
            ),
            "read_exit": 1,
        }
    )
    transport = kdna_native.read("asset.kdna", "catalog", 1000)
    assert transport["ok"] is False
    assert transport["kind"] == "transport_failure"
    assert transport["status"] == "READ_CORE_CAPABILITY_UNAVAILABLE"
    assert transport["transport_failure"]["delivery"] == "not_confirmed"


def test_output_limit_fails_closed(tmp_path, monkeypatch):
    _, _, scenario = _fake_install(tmp_path, monkeypatch)
    payload = _channel("read_envelope", _envelope())
    payload["pad"] = "x" * 400
    scenario({"read": payload, "read_exit": 0})
    monkeypatch.setattr(kdna_native, "MAX_JSON_BYTES", 200)
    result = kdna_native.read("asset.kdna", "catalog", 1000)
    assert result["ok"] is False
    assert result["error"] == "KDNA_CLI_OUTPUT_LIMIT"
    assert "envelope" not in result


def test_session_expand_reuses_handle(tmp_path, monkeypatch):
    _, _, scenario = _fake_install(tmp_path, monkeypatch)
    exact = _channel("read_envelope", _envelope())
    expanded = _channel(
        "read_envelope",
        _envelope(
            content={
                "catalog": [{"judgment_id": "j:test"}],
                "selected": {"asset_id": "asset:test", "asset_version": "1.0.0", "judgment_ids": ["j:test"]},
                "expansion_handles": [],
                "closure": [{"id": "expanded"}],
            }
        ),
    )
    scenario(
        {
            "read": _channel("read_envelope", _envelope()),
            "read_exit": 0,
            "session": {"exact": exact, "expand": expanded},
        }
    )
    result = kdna_native.session_expand(
        "asset.kdna",
        {"asset_id": "asset:test", "asset_version": "1.0.0", "judgment_ids": ["j:test"]},
        1000,
    )
    assert result["ok"] is True
    assert result["exact"]["ok"] is True
    assert result["expand"]["ok"] is True
    assert result["exact"]["snapshot_id"] == result["expand"]["snapshot_id"]
    assert result["session"]["exit_code"] == 0


def test_create_and_source_argv_pass_through(tmp_path, monkeypatch):
    _, src, scenario = _fake_install(tmp_path, monkeypatch)
    scenario(
        {
            "create": {"status": "saved", "output": {"sha256": "a"}},
            "source-open": {"status": "source_opened"},
            "source-pack": {"status": "saved", "output": {"sha256": "b"}},
        }
    )
    created = kdna_native.create("author.json", "out.kdna")
    assert created["ok"] is True
    argv = json.loads((src / "argv.json").read_text(encoding="utf-8"))
    assert argv[:2] == ["create", str(Path("author.json").resolve())]
    assert "--allow-create" in argv and "--output" in argv

    opened = kdna_native.source_open("a.kdna", "sha256:" + "0" * 64)
    assert opened["ok"] is True
    argv = json.loads((src / "argv.json").read_text(encoding="utf-8"))
    assert argv[0] == "source-open"
    assert argv[argv.index("--expected-a") + 1] == "sha256:" + "0" * 64
    assert "--allow-source" in argv

    packed = kdna_native.source_pack("a.kdna", "edits.json", "sha256:" + "1" * 64, "new.kdna")
    assert packed["ok"] is True
    argv = json.loads((src / "argv.json").read_text(encoding="utf-8"))
    assert argv[0] == "source-pack"
    assert argv[argv.index("--expected-a") + 1] == "sha256:" + "1" * 64
    assert argv[argv.index("--output") + 1] == str(Path("new.kdna").resolve())


# --------------------------------------------------------------------------- #
# Integration with the exact cold install (opt-in by environment)
# --------------------------------------------------------------------------- #

REAL_CLI = os.environ.get(kdna_native.ENV_CLI_JS)
EXAMPLE_DIR = os.environ.get("KDNA_NATIVE_EXAMPLE_DIR")
SMOKE = os.environ.get("KDNA_NATIVE_SMOKE") == "1"
PUBLISHED_EXAMPLE_DIR = os.environ.get("KDNA_NATIVE_PUBLISHED_EXAMPLE_DIR")
LEGACY_CLI_JS = os.environ.get("KDNA_NATIVE_LEGACY_CLI_JS")
LEGACY_ASSET = os.environ.get("KDNA_NATIVE_LEGACY_ASSET")


def _asset(version: str) -> Path:
    return Path(EXAMPLE_DIR or "") / f"team-update-{version}.kdna"


@pytest.mark.skipif(
    not (REAL_CLI and LEGACY_CLI_JS and PUBLISHED_EXAMPLE_DIR),
    reason="release comparison requires both pinned CLIs and the released assets",
)
@pytest.mark.parametrize(("filename", "count"), [
    ("kdna-human-writing-system-1.0.1.zh-CN.kdna", 22),
    ("kdna-code-review-system-1.0.2.zh-CN.kdna", 22),
    ("kdna-whitepaper-2.2.2.zh-CN.kdna", 44),
])
def test_real_release_asset_admission_and_multi_selection(tmp_path, monkeypatch, filename, count):
    from coworker.tools.kdna_library import KdnaLibrary

    asset = Path(PUBLISHED_EXAMPLE_DIR) / filename
    sha = hashlib.sha256(asset.read_bytes()).hexdigest()
    assert asset.with_suffix(".kdna.sha256").read_text(encoding="utf-8").split()[0] == sha
    library = KdnaLibrary(tmp_path / "library")
    with monkeypatch.context() as legacy:
        legacy.setenv(kdna_native.ENV_CLI_JS, LEGACY_CLI_JS)
        denied = library.install(str(asset))
        assert denied["ok"] is False
        assert denied["probe"]["native"]["inspection"]["raw"]["reason"] == "SECTION_TYPED_SHAPE"
        assert library.assets() == []

    installed = library.install(str(asset))
    assert installed["ok"] is True, installed
    entry = installed["entry"]
    catalog = library.native_read(entry["asset_id"], entry["version"])
    assert catalog["status"] == "catalog_only"
    assert len(catalog["catalog"]) == count
    judgment_ids = [row["judgment_id"] for row in catalog["catalog"][:2]]
    selection = {"asset_id": entry["asset_id"], "asset_version": entry["version"],
                 "judgment_ids": judgment_ids[::-1]}
    exact = library.native_read(entry["asset_id"], entry["version"], "exact_selection", selection)
    assert exact["ok"] is True, exact
    assert exact["selection"]["judgment_ids"] == judgment_ids
    assert set(judgment_ids) <= {
        item["target"]["id"] for item in exact["envelope"]["content"]["closure"]
        if item["role"] == "judgment"
    }
    assert hashlib.sha256(asset.read_bytes()).hexdigest() == sha


@pytest.mark.skipif(
    not (REAL_CLI and LEGACY_CLI_JS and LEGACY_ASSET),
    reason="upgrade comparison requires both pinned CLIs and the October asset",
)
def test_real_legacy_work_asset_reads_with_both_toolchains(tmp_path, monkeypatch):
    from coworker.task_judgment import normalize_content
    from coworker.tools.kdna_library import KdnaLibrary

    library = KdnaLibrary(tmp_path / "library")
    with monkeypatch.context() as legacy:
        legacy.setenv(kdna_native.ENV_CLI_JS, LEGACY_CLI_JS)
        installed = library.install(LEGACY_ASSET)
        assert installed["ok"] is True, installed
        asset = installed["entry"]
        aid, version = asset["asset_id"], asset["version"]
        catalog = library.native_read(aid, version)
        assert len(catalog["catalog"]) == 3
        judgment_id = catalog["catalog"][0]["judgment_id"]
        selection = {"asset_id": aid, "asset_version": version, "judgment_ids": [judgment_id]}
        before = library.native_read(aid, version, "exact_selection", selection)
    after = KdnaLibrary(library.root).native_read(aid, version, "exact_selection", selection)
    assert before["ok"] and after["ok"], (before, after)
    assert before["asset_sha256"] == after["asset_sha256"]
    assert normalize_content(before["envelope"]["content"]) == normalize_content(after["envelope"]["content"])


@pytest.mark.skipif(not (REAL_CLI and EXAMPLE_DIR), reason="real CLI evidence requires env")
def test_real_catalog_and_exact_both_versions():
    binding = kdna_native.resolve_cli()
    assert binding["cli_version"] == kdna_native.CLI_VERSION
    for version in ("1.0.0", "1.1.0"):
        catalog = kdna_native.read(str(_asset(version)), "catalog", 1_000_000)
        assert catalog["ok"] is True, catalog
        assert catalog["channel"] == "read_envelope"
        assert catalog["status"] == "catalog_only"
        assert catalog["diagnostics"] == []
        assert catalog["tuple"]["read"] == "kdna.read/0.7.0-candidate"

        exact = kdna_native.read(
            str(_asset(version)),
            "exact_selection",
            1_000_000,
            selection={
                "asset_id": "asset:team-update-format",
                "asset_version": version,
                "judgment_ids": ["update:order"],
            },
        )
        assert exact["ok"] is True, exact
        assert exact["status"] == "ready"
        assert exact["selection"]["judgment_ids"] == ["update:order"]
        assert exact["expansion_handles"]
        for result in (catalog, exact):
            # Receipt fields can vary by process. Check the exact byte budget
            # against this delivered UTF-8 envelope.
            size = len(json.dumps(result["envelope"], ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")).encode("utf-8"))
            assert int(result["budget"]["required_bytes"]) == size
            assert int(result["budget"]["actual_bytes"]) == size


@pytest.mark.skipif(not (REAL_CLI and EXAMPLE_DIR), reason="real CLI evidence requires env")
def test_real_wrong_asset_and_budget_are_distinct():
    selection = {
        "asset_id": "asset:wrong-id",
        "asset_version": "1.0.0",
        "judgment_ids": ["update:order"],
    }
    rejected = kdna_native.read(
        str(_asset("1.0.0")), "exact_selection", 1_000_000, selection=selection
    )
    assert rejected["ok"] is False
    assert rejected["kind"] == "read_rejection"
    assert rejected["error"] == "READ_ASSET_MISMATCH"

    too_small = kdna_native.read(
        str(_asset("1.0.0")),
        "exact_selection",
        1,
        selection={
            "asset_id": "asset:team-update-format",
            "asset_version": "1.0.0",
            "judgment_ids": ["update:order"],
        },
    )
    assert too_small["ok"] is False
    assert too_small["kind"] == "no_body_control"
    assert too_small["control_code"] == "READ_RESPONSE_BUDGET_TOO_SMALL"
    assert too_small["body_bytes"] == 0


@pytest.mark.skipif(not (REAL_CLI and EXAMPLE_DIR and SMOKE), reason="smoke requires real CLI + examples")
def test_real_session_expand_both_versions():
    for version in ("1.0.0", "1.1.0"):
        result = kdna_native.session_expand(
            str(_asset(version)),
            {
                "asset_id": "asset:team-update-format",
                "asset_version": version,
                "judgment_ids": ["update:order"],
            },
            1_000_000,
        )
        assert result["ok"] is True, result
        assert result["exact"]["ok"] is True
        assert result["expand"]["ok"] is True
        assert result["exact"]["snapshot_id"] == result["expand"]["snapshot_id"]
        assert result["session"]["exit_code"] == 0


@pytest.mark.skipif(not (REAL_CLI and EXAMPLE_DIR and SMOKE), reason="smoke requires real CLI + examples")
def test_real_source_pack_deterministic(tmp_path):
    original = _asset("1.0.0")
    original_sha = hashlib.sha256(original.read_bytes()).hexdigest()
    output = tmp_path / "packed.kdna"
    result = kdna_native.source_pack(
        str(original),
        str(Path(EXAMPLE_DIR) / "revision.edits.json"),
        "sha256:" + original_sha,
        str(output),
    )
    assert result["ok"] is True, result
    assert result["status"] == "saved"
    assert hashlib.sha256(output.read_bytes()).hexdigest() == (
        "5f72c09990a2b0dfd2a61c57faf24e82d00f2ba11245c0ab76ad94fae5dc72bf"
    )
    assert hashlib.sha256(original.read_bytes()).hexdigest() == original_sha


@pytest.mark.skipif(not (REAL_CLI and EXAMPLE_DIR and SMOKE), reason="smoke requires real CLI + examples")
def test_real_create_and_read_back(tmp_path):
    author = Path(kdna_native.resolve_cli()["cli_dir"]) / "examples" / "team-update" / "author.json"
    output = tmp_path / "created.kdna"
    created = kdna_native.create(str(author), str(output))
    assert created["ok"] is True, created
    assert created["status"] == "saved"
    assert hashlib.sha256(output.read_bytes()).hexdigest() == (
        "1482397a3b27ebd6164b3568f2dd2de445ca399c4695771e12177b49affde47b"
    )
    read_back = kdna_native.read(str(output), "catalog", 1_000_000)
    assert read_back["ok"] is True, read_back
    assert read_back["asset"]["asset_id"] == "asset:team-update-format"


@pytest.mark.skipif(not REAL_CLI, reason="requires pinned @aikdna/kdna-cli@0.47.1 via COWORKER_KDNA_CLI_JS")
def test_real_0471_full_surface_draft_compact_section_assets_diff_review_protect(tmp_path):
    """End-to-end verification of @aikdna/kdna-cli@0.47.1 subcommands & flags."""
    draft_a = {
        "format": "kdna.draft/1",
        "asset": {
            "id": "native-surface-check",
            "type": "domain",
            "title": "Native surface check",
            "summary": "Verifies 0.47.1 flags end-to-end.",
            "language": "en",
            "version": "0.1.0",
            "keywords": ["testing", "protocol"],
        },
        "scope": "Automated verification of 0.47.1 CLI flags.",
        "actors": [{"id": "author", "name": "Test Author", "kind": "person"}],
        "highest_question": "Does the 0.47.1 native adapter support all modern flags?",
        "boundaries": "Applies only to automated test fixtures.",
        "sections": [
            {"id": "sec:core", "title": "Core Rules", "judgments": ["j:one"]},
        ],
        "judgments": [
            {
                "id": "j:one",
                "focus": "Compact body reading",
                "statement": "Prefer compact body views for context-budgeted reads.",
                "applies_when": "Reading selected judgments into an agent prompt.",
                "boundaries": "Do not omit safety boundaries or misuse warnings.",
                "misuse": ["Never strip boundaries when compacting."],
                "method": {
                    "term": "tradeoff",
                    "roles": {
                        "options": "Compact body JSON vs raw full IR envelope.",
                        "factors": "Token efficiency vs mandatory safety closure.",
                        "priority_rule": "Preserve full safety closure while dropping IR wrapper bloat.",
                    },
                },
            }
        ],
    }
    draft_a_path = tmp_path / "draft-a.json"
    draft_a_path.write_text(json.dumps(draft_a), encoding="utf-8")

    # validate-input & compile
    validated_in = kdna_native.validate_input(str(draft_a_path))
    assert validated_in["ok"] is True, validated_in
    compiled = kdna_native.compile_draft(str(draft_a_path))
    assert compiled["ok"] is True and isinstance(compiled["authored"], dict), compiled

    # create --draft
    kdna_a = tmp_path / "a.kdna"
    created_a = kdna_native.create(str(draft_a_path), str(kdna_a), draft=True)
    assert created_a["ok"] is True and kdna_a.is_file(), created_a

    # validate --system
    val_sys = kdna_native.validate(str(kdna_a), system=True)
    assert val_sys["ok"] is True and val_sys["system"]["status"] == "clean", val_sys

    # read --view body --compact (by judgment_id AND by --section)
    compact = kdna_native.read(
        str(kdna_a),
        "exact_selection",
        selection={
            "asset_id": "asset:native-surface-check",
            "asset_version": "0.1.0",
            "judgment_ids": ["j:one"],
        },
        view="body",
        compact=True,
    )
    assert compact["ok"] is True and compact["kind"] == "compact_view", compact
    assert compact["compact"] == "kdna.read.compact/1.2.0"
    assert compact["loaded_judgment_ids"] == ["j:one"]

    # overview & degrade floor & expand-target (0.47.5 surface)
    ov = kdna_native.overview(str(kdna_a), budget=16000)
    assert ov["ok"] is True and ov["kind"] == "overview", ov
    assert ov["overview"] == "kdna.read.overview/1.0.0"
    assert ov["artifact_digest"].startswith("sha256:")

    too_small = kdna_native.read(
        str(kdna_a),
        "exact_selection",
        selection={
            "asset_id": "asset:native-surface-check",
            "asset_version": "0.1.0",
            "judgment_ids": ["j:one"],
        },
        view="body",
        compact=True,
        budget=120,
        budget_strategy="degrade",
    )
    assert too_small["ok"] is False and too_small["error"] == "READ_BUDGET_INSUFFICIENT", too_small
    assert isinstance((too_small.get("budget") or {}).get("floor_bytes"), str)

    expanded = kdna_native.expand_target(str(kdna_a), "judgment:j:one", budget=16000)
    assert expanded["ok"] is True and expanded["kind"] == "compact_view", expanded

    by_section = kdna_native.read(
        str(kdna_a),
        "exact_selection",
        section="sec:core",
        view="body",
        compact=True,
    )
    assert by_section["ok"] is True and by_section["kind"] == "compact_view", by_section

    # Second version for diff & multi-asset --assets catalog
    draft_b = json.loads(json.dumps(draft_a))
    draft_b["asset"]["version"] = "0.2.0"
    draft_b["judgments"][0]["statement"] = "Always prefer compact body views for prompt injection."
    draft_b_path = tmp_path / "draft-b.json"
    draft_b_path.write_text(json.dumps(draft_b), encoding="utf-8")
    kdna_b = tmp_path / "b.kdna"
    assert kdna_native.create(str(draft_b_path), str(kdna_b), draft=True)["ok"] is True

    multi = kdna_native.read_assets([str(kdna_a), str(kdna_b)])
    assert multi["ok"] is True and multi["kind"] == "multi_catalog", multi
    assert multi["asset_count"] == 2

    # Persistent --session pool (single + multi-asset with artifact_digest disambiguation)
    try:
        sess_ov = kdna_native.session_read_overview(str(kdna_a), budget=16000)
        assert sess_ov["ok"] is True and sess_ov["kind"] == "overview", sess_ov
        sess_multi = kdna_native.session_read_catalog([str(kdna_a), str(kdna_b)])
        assert sess_multi["ok"] is True and sess_multi["asset_count"] == 2, sess_multi
        digest_b = sess_multi["assets"][1]["artifact_digest"]
        sess_exact = kdna_native.session_read_exact(
            [str(kdna_a), str(kdna_b)],
            {
                "asset_id": "asset:native-surface-check",
                "asset_version": "0.2.0",
                "judgment_ids": ["j:one"],
            },
            budget=16000,
            artifact_digest=digest_b,
        )
        assert sess_exact["ok"] is True and sess_exact["asset"]["asset_version"] == "0.2.0", sess_exact
    finally:
        kdna_native.close_read_sessions()

    # diff
    diffed = kdna_native.diff(str(kdna_a), str(kdna_b))
    assert diffed["ok"] is True and diffed["diff"]["format"] == "kdna.diff/1", diffed

    # review (json & markdown)
    rev_json = kdna_native.review(str(kdna_a), format="json")
    assert rev_json["ok"] is True and rev_json["review"]["format"] == "kdna.review/1", rev_json
    rev_md = kdna_native.review(str(kdna_a), format="markdown")
    assert rev_md["ok"] is True and "Native surface check" in rev_md["content"], rev_md

    # protect -> inspect --metadata -> read locked via --password-fd -> unprotect
    locked = tmp_path / "locked.kdna"
    prot = kdna_native.protect(str(kdna_a), str(locked), passphrase="local-test-passphrase")
    assert prot["ok"] is True and locked.is_file(), prot

    meta = kdna_native.inspect(str(locked), metadata=True)
    assert meta["ok"] is True and meta["status"] == "metadata_only" and meta["locked"] is True, meta

    locked_ov = kdna_native.overview(str(locked), budget=16000, passphrase="local-test-passphrase")
    assert locked_ov["ok"] is True and locked_ov["kind"] == "overview", locked_ov

    restored = tmp_path / "restored.kdna"
    unprot = kdna_native.unprotect(str(locked), str(restored), passphrase="local-test-passphrase")
    assert unprot["ok"] is True and restored.is_file(), unprot


def test_password_transport_uses_fd_not_env_or_argv_on_posix():
    if os.name == "nt":
        pytest.skip("POSIX pipe fd transport test")
    secret = "ultra-secret-passphrase-test"
    with kdna_native._PasswordTransport() as pw:
        pw.add(passphrase=secret)
        assert pw.flags[0] == "--password-fd"
        assert secret not in " ".join(pw.flags)
        assert pw.extra_env == {}
        assert len(pw.pass_fds) == 1
        fd = pw.pass_fds[0]
        assert fd >= 3
        raw = os.read(fd, 4096).decode("utf-8")
        assert raw == secret + "\n"


def test_create_rejects_invalid_compression_value(tmp_path, monkeypatch):
    _, cli_src, _ = _fake_install(tmp_path, monkeypatch)
    draft = tmp_path / "draft.json"
    draft.write_text("{}", encoding="utf-8")
    res = kdna_native.create(str(draft), str(tmp_path / "out.kdna"), draft=True, compression="gzip-bogus")
    assert res["ok"] is False
    assert res["error"] == "KDNA_COMPRESSION_INVALID"
    assert not (cli_src / "argv.json").exists()


def test_real_0478_rfc0024_tier1_compressed_and_stored_end_to_end_parity(
    tmp_path, offline_046_cli, official_060_samples
):
    """End-to-end Python coworker & CLI 0.47.8 regression for RFC-0024 Tier-1 compressed and STORED 0.6.0 assets."""
    import zipfile

    from coworker.kdna_injection import active_capsule_context
    from coworker.tools.kdna_activation import KdnaActivationStore

    draft_json = official_060_samples / "reading-room.json"
    checked_in_stored = official_060_samples / "reading-room.kdna"
    checked_in_tier1 = official_060_samples / "reading-room-tier1.kdna"
    assert draft_json.is_file() and checked_in_stored.is_file() and checked_in_tier1.is_file()

    # 1. Freshly compile both STORED (--compression none) and RFC-0024 Tier-1 (--compression rfc0024-tier1)
    #    from the same Apache-2.0 draft via pinned @aikdna/kdna-cli@0.47.8.
    fresh_stored = tmp_path / "fresh-stored.kdna"
    fresh_tier1 = tmp_path / "fresh-tier1.kdna"

    res_stored = kdna_native.create(str(draft_json), str(fresh_stored), draft=True, compression="none")
    assert res_stored["ok"] is True and fresh_stored.is_file(), res_stored

    res_tier1 = kdna_native.create(str(draft_json), str(fresh_tier1), draft=True, compression="rfc0024-tier1")
    assert res_tier1["ok"] is True and fresh_tier1.is_file(), res_tier1

    # Verify wire-level container properties directly on disk.
    with zipfile.ZipFile(fresh_stored) as zf_s, zipfile.ZipFile(fresh_tier1) as zf_t:
        manifest_s = json.loads(zf_s.read("kdna.json"))
        manifest_t = json.loads(zf_t.read("kdna.json"))
        assert manifest_s["format_version"] == "0.6.0"
        assert manifest_s["payload"]["encoding"] == "strict-cbor-frames"
        assert zf_s.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        assert zf_s.getinfo("kdna.json").compress_type == zipfile.ZIP_STORED

        assert manifest_t["format_version"] == "0.6.0"
        assert manifest_t["payload"]["encoding"] == "strict-cbor-frames-compressed/1"
        assert zf_t.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        assert zf_t.getinfo("kdna.json").compress_type == zipfile.ZIP_DEFLATED
        assert any(
            isinstance(row, dict) and row.get("compression") == "deflate-raw"
            for row in manifest_t["payload"]["tables"]
        )
    assert fresh_tier1.stat().st_size < fresh_stored.stat().st_size

    def _read_cli_and_coworker_semantics(asset_path: Path, ws_name: str) -> dict[str, Any]:
        inspected = kdna_native.inspect(str(asset_path))
        assert inspected["ok"] is True, inspected

        validated = kdna_native.validate(str(asset_path), system=True)
        assert validated["ok"] is True, validated
        assert validated["system"]["status"] == "clean", validated

        ov = kdna_native.overview(str(asset_path), budget=32_000)
        assert ov["ok"] is True and ov["kind"] == "overview", ov

        cat = kdna_native.read(str(asset_path), "catalog", 1_000_000)
        assert cat["ok"] is True, cat
        catalog_pairs = [(row["judgment_id"], row["focus"]) for row in cat["catalog"]]

        exact = kdna_native.read(
            str(asset_path),
            "exact_selection",
            selection={
                "asset_id": "asset:reading-room-fixture",
                "asset_version": "1.0.0",
                "judgment_ids": ["judgment:due", "judgment:renew"],
            },
            view="body",
            compact=True,
            budget=64_000,
        )
        assert exact["ok"] is True and exact["kind"] == "compact_view", exact
        statements = {
            item["id"]: item["body"]["core_expression"]["statement"]
            for item in exact["judgments"]
        }

        # Full coworker activation + selective injection pipeline.
        ws = tmp_path / ws_name
        ws.mkdir()
        activated = KdnaActivationStore(ws).activate(str(asset_path), confirmed=True)
        assert activated["ok"] is True, activated

        sel_block, sel_meta = active_capsule_context(
            ws, compact=True, query="When is a loan due on a closed day?"
        )
        assert sel_meta is not None and sel_meta["injection_mode"] in ("exact_selection", "read_all"), sel_meta
        assert "A loan due on a closed day may be returned on the next open day." in sel_block

        return {
            "asset_id": ov["asset"]["asset_id"],
            "asset_version": ov["asset"]["asset_version"],
            "title": ov["asset"]["title"],
            "catalog": catalog_pairs,
            "statements": statements,
            "injected_judgments": sorted(
                c["judgment_id"]
                for c in sel_meta.get("adopted", [])
                if c.get("section") == "judgments" and c.get("judgment_id")
            ),
        }

    baseline = _read_cli_and_coworker_semantics(fresh_stored, "ws-fresh-stored")
    tier1_sem = _read_cli_and_coworker_semantics(fresh_tier1, "ws-fresh-tier1")
    checked_stored_sem = _read_cli_and_coworker_semantics(checked_in_stored, "ws-checked-stored")
    checked_tier1_sem = _read_cli_and_coworker_semantics(checked_in_tier1, "ws-checked-tier1")

    assert tier1_sem == baseline
    assert checked_stored_sem == baseline
    assert checked_tier1_sem == baseline
    assert baseline["catalog"] == [
        ("judgment:due", "When is a loan due?"),
        ("judgment:renew", "When can a loan be renewed?"),
    ]
    assert baseline["statements"] == {
        "judgment:due": "A loan due on a closed day may be returned on the next open day.",
        "judgment:renew": "Renew a loan once if nobody else has reserved the same item.",
    }
    assert "judgment:due" in baseline["injected_judgments"]


def test_extract_trace_argv_and_format_validation(tmp_path, monkeypatch):
    _, cli_src, scenario = _fake_install(tmp_path, monkeypatch)
    bad = kdna_native.extract_trace(request={"traces": []}, format="xml")
    assert bad["ok"] is False
    assert bad["error"] == "KDNA_EXTRACT_TRACE_FORMAT_INVALID"
    assert not (cli_src / "argv.json").exists()

    scenario(
        {
            "extract-trace": {
                "status": "extracted",
                "ok": True,
                "schema": "kdna.trace-crystallization/1",
                "format": "json",
                "draft": {"format": "kdna.draft/1", "judgments": []},
            }
        }
    )
    res = kdna_native.extract_trace(
        request={"traces": [{"rationale": "Never log secrets."}]},
        asset_id="smoke-id",
        language="en",
        format="json",
    )
    assert res["ok"] is True, res
    argv = json.loads((cli_src / "argv.json").read_text(encoding="utf-8"))
    assert argv[:3] == ["extract-trace", "--input", "-"]
    assert "--asset-id" in argv and "smoke-id" in argv
    assert "--format" in argv and "json" in argv
