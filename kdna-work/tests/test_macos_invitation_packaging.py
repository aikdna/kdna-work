from __future__ import annotations

import runpy
import sysconfig
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest


PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
WHEEL_LICENSES = {
    "slack-bolt": "LICENSE",
    "slack-sdk": "LICENSE",
    "h11": "LICENSE.txt",
    "idna": "LICENSE.md",
    "starlette": "LICENSE.md",
}


@pytest.fixture
def cpython_notice(tmp_path, monkeypatch):
    source = tmp_path / "stdlib/LICENSE.txt"
    source.parent.mkdir()
    source.write_bytes(b"Complete CPython license\n")
    get_path = sysconfig.get_path

    def get_test_path(name, *args, **kwargs):
        return str(source.parent) if name == "stdlib" else get_path(name, *args, **kwargs)

    monkeypatch.setattr(sysconfig, "get_path", get_test_path)
    return source


def _wheel_license(tmp_path, distribution):
    folder = f"{distribution.replace('-', '_')}-1.0.dist-info"
    source = tmp_path / folder / "licenses" / WHEEL_LICENSES[distribution]
    source.parent.mkdir(parents=True)
    source.write_bytes(f"Complete upstream license text for {distribution}\n".encode())
    return source, folder


def _app_with_python(tmp_path, modules, cpython_notice):
    writers = pytest.importorskip("PyInstaller.archive.writers")
    app = tmp_path / "Work.app"
    sidecar = app / "Contents/Resources/sidecar"
    sidecar.mkdir(parents=True)
    pyz = tmp_path / "classes.pyz"
    writers.ZlibArchiveWriter(pyz, [(module, "-", "PYMODULE") for module in modules])
    writers.CArchiveWriter(sidecar / "kdna-work-server", [("PYZ.pyz", pyz, False, "z")], "Python")
    bundled_python = sidecar / "_internal/third-party-licenses/CPython/LICENSE.txt"
    bundled_python.parent.mkdir(parents=True)
    bundled_python.write_bytes(cpython_notice.read_bytes())
    (sidecar.parent / "NOTICE").write_text("CPython\n", encoding="utf-8")
    return app, sidecar


@pytest.mark.parametrize("profile", [None, "invitation"])
def test_spec_collects_notices_and_excludes_the_legacy_telegram_wheel(tmp_path, monkeypatch, cpython_notice, profile):
    hooks = pytest.importorskip("PyInstaller.utils.hooks")
    monkeypatch.delenv("COWORKER_KDNA_NATIVE_BUNDLE", raising=False)
    monkeypatch.delenv("COWORKER_KDNA_NATIVE_REQUIRED", raising=False)
    monkeypatch.delenv("APPLE_SIGNING_IDENTITY", raising=False)
    if profile is None:
        monkeypatch.delenv("COWORKER_MACOS_PACKAGE_PROFILE", raising=False)
    else:
        monkeypatch.setenv("COWORKER_MACOS_PACKAGE_PROFILE", profile)
    monkeypatch.setattr("sys.platform", "darwin")
    collected = []

    def collect(name):
        collected.append(name)
        return [name, f"{name}.one"]

    monkeypatch.setattr(hooks, "collect_submodules", collect)
    monkeypatch.setattr(hooks, "collect_all", lambda name: ([], [], [name]))
    metadata_paths, license_paths = {}, []
    for name in WHEEL_LICENSES:
        source, folder = _wheel_license(tmp_path, name)
        metadata_paths[name] = [(str(source.parent.parent), folder)]
        license_paths.append((str(source), f"{folder}/licenses"))
    monkeypatch.setattr(hooks, "copy_metadata", lambda name: metadata_paths.get(name, []))
    spec = runpy.run_path(str(PACKAGING / "kdna-work-server.spec"), init_globals={
        "SPECPATH": str(PACKAGING),
        "Analysis": lambda _entry, **opts: SimpleNamespace(pure=[], scripts=[], **opts),
        "PYZ": lambda *args: None,
        "EXE": lambda *args, **kwargs: None,
        "COLLECT": lambda *args, **kwargs: None,
    })
    analysis = spec["a"]
    assert "telegram" in analysis.excludes
    assert {"playwright", "pytest", "_pytest"} <= set(analysis.excludes)
    assert "telegram" not in collected
    assert "telegram.one" not in analysis.hiddenimports
    assert "slack_bolt.one" in analysis.hiddenimports
    assert "coworker.one" in analysis.hiddenimports
    assert all(item in analysis.datas for item in license_paths)
    assert (str(cpython_notice), "third-party-licenses/CPython") in analysis.datas


@pytest.mark.parametrize("leak", [None, "pyz", "distribution", "zip"])
def test_final_app_gate_checks_real_archive_tables_and_loose_resources(tmp_path, cpython_notice, leak):
    pytest.importorskip("PyInstaller.archive.readers")
    check = runpy.run_path(str(PACKAGING / "check_macos_invitation.py"))["check_macos_app"]
    modules = ["coworker.connectors.senders", "httpx"]
    if leak == "pyz":
        modules.append("telegram.ext")
    app, sidecar = _app_with_python(tmp_path, modules, cpython_notice)
    (sidecar / "telegram.svg").write_text("<svg/>")  # stateless connector branding is allowed
    if leak == "distribution":
        (sidecar / "python_telegram_bot-22.8.dist-info").mkdir()
    if leak == "zip":
        with ZipFile(sidecar / "base_library.zip", "w") as archive:
            archive.writestr("telegram/__init__.pyc", "fixture")
    if leak is None:
        check(app)
    else:
        with pytest.raises(ValueError, match="Telegram SDK present"):
            check(app)


@pytest.mark.parametrize("profile", ["invitation", "full"])
@pytest.mark.parametrize(("problem", "distribution"), [
    (None, None), ("missing", "slack-sdk"), ("altered", "slack-bolt"), ("missing its attribution", "slack-sdk"),
    ("missing", "CPython"), ("altered", "h11"), ("missing", "idna"), ("altered", "starlette"),
])
def test_final_app_requires_original_bundled_licenses(tmp_path, monkeypatch, cpython_notice, profile, problem, distribution):
    hooks = pytest.importorskip("PyInstaller.utils.hooks")
    modules = ["coworker.connectors.senders", "httpx", *(name.replace("-", "_") for name in WHEEL_LICENSES)]
    if profile == "full":
        modules.append("telegram.ext")
    app, sidecar = _app_with_python(tmp_path, modules, cpython_notice)
    if distribution == "CPython":
        (sidecar / "_internal/third-party-licenses/CPython/LICENSE.txt").unlink()
    attribution = ["CPython", *[name.replace("-", "_") for name in WHEEL_LICENSES
                                if name != distribution or problem != "missing its attribution"]]
    notice = "\n".join(attribution) + "\n"
    (sidecar.parent / "NOTICE").write_text(notice, encoding="utf-8")
    metadata = {}
    for name in WHEEL_LICENSES:
        source, folder = _wheel_license(tmp_path, name)
        metadata[name] = [(str(source.parent.parent), folder)]
        if name == distribution and problem == "missing":
            continue
        packaged = sidecar / "_internal" / folder / "licenses" / source.name
        packaged.parent.mkdir(parents=True)
        packaged.write_bytes(b"Truncated\n" if name == distribution and problem == "altered" else source.read_bytes())
    monkeypatch.setattr(hooks, "copy_metadata", metadata.__getitem__)
    check = runpy.run_path(str(PACKAGING / "check_macos_invitation.py"))["check_macos_app"]
    if problem:
        with pytest.raises(ValueError, match=rf"{distribution}.*{problem}"):
            check(app, profile=profile)
    else:
        check(app, profile=profile)


@pytest.mark.parametrize("profile", ["invitation", "full"])
@pytest.mark.parametrize("defect", ["playwright_dir", "playwright_pyz", "pytest_pyz", "extra_node"])
def test_final_app_rejects_playwright_pytest_and_extra_node_binaries(tmp_path, cpython_notice, profile, defect):
    pytest.importorskip("PyInstaller.archive.readers")
    check = runpy.run_path(str(PACKAGING / "check_macos_invitation.py"))["check_macos_app"]
    modules = ["coworker.connectors.senders", "httpx"]
    if defect == "playwright_pyz":
        modules.append("playwright.sync_api")
    if defect == "pytest_pyz":
        modules.append("pytest")
    app, sidecar = _app_with_python(tmp_path, modules, cpython_notice)
    pinned_node = sidecar / "_internal/kdna-native/bin/node"
    pinned_node.parent.mkdir(parents=True)
    pinned_node.write_bytes(b"pinned-node")
    if defect == "playwright_dir":
        pw = sidecar / "_internal/playwright/driver/node"
        pw.parent.mkdir(parents=True)
        pw.write_bytes(b"extra-node")
    if defect == "extra_node":
        extra = sidecar / "_internal/other/bin/node"
        extra.parent.mkdir(parents=True)
        extra.write_bytes(b"extra-node")
    expected = "Multiple Node.js binaries" if defect == "extra_node" else "Forbidden dev/browser"
    with pytest.raises(ValueError, match=expected):
        check(app, profile=profile)
