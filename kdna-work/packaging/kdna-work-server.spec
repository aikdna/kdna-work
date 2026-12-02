# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the bundled `kdna-work-server` (desktop sidecar).

One-DIR bundle (exe + `_internal/` support folder) shipped via Tauri's `resources` slot.
It used to be a onefile binary in the externalBin slot, but onefile self-extracts its whole
archive to a temp dir on EVERY launch — 6-7s of "Starting coworker…" splash (measured; the
actual Python import is ~0.5s). The wrinkles handled here:
  - aisuite is a regular pip dependency (git-pinned in pyproject.toml); collect coworker +
    aisuite submodules from the venv.
  - uvicorn loads its protocol/lifespan impls dynamically → collect_all.
  - certifi's CA bundle must ship for TLS (OpenAI, web search, Telegram/Slack).
  - messaging extras (slack_bolt, telegram) are optional; the macOS invitation
    profile retains Slack support and excludes the Telegram listener SDK.

Cross-platform: paths are derived from this spec's own location (SPECPATH), never hardcoded,
so the same spec builds native binaries on macOS, Windows, and Linux. On Windows PyInstaller
appends `.exe` to `name`. The binary is built as a normal console app on every OS — a windowed
(console=False) build leaves sys.stdout/stderr as None, which breaks uvicorn's startup logging
and hangs the server. To avoid a console window flashing in the desktop app, the Tauri shell
spawns this sidecar with the Windows CREATE_NO_WINDOW flag (see src-tauri/src/lib.rs), which
hides the window while keeping stdio intact.
"""

import os
import runpy
import sys
from importlib.metadata import PackageNotFoundError
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

# SPECPATH is injected by PyInstaller and points at this file's directory
# (<repo>/packaging). Derive everything else from it — no hardcoded paths.
PACKAGING = SPECPATH
ROOT = os.path.dirname(PACKAGING)

IS_WINDOWS = sys.platform == "win32"

# Experimental (use-at-your-own-risk) connectors are excluded from official builds: the code
# is stripped, not just disabled. Self-builders opt in with COWORKER_EXPERIMENTAL=1; the
# loader in coworker/connectors/descriptors.py treats the missing package as a no-op.
INCLUDE_EXPERIMENTAL = os.environ.get("COWORKER_EXPERIMENTAL") == "1"
MACOS_PACKAGE_PROFILE = os.environ.get("COWORKER_MACOS_PACKAGE_PROFILE", "full")
if MACOS_PACKAGE_PROFILE not in {"full", "invitation"}:
    raise SystemExit("COWORKER_MACOS_PACKAGE_PROFILE must be full or invitation")
INVITATION = MACOS_PACKAGE_PROFILE == "invitation"
if INVITATION and sys.platform != "darwin":
    raise SystemExit("The invitation package profile is for macOS")

hiddenimports = []
datas = [("../coworker/offline-session-pins.json", "coworker")]
binaries = []

# kdna work first-run sample asset (coworker/data/samples/judgment.kdna): the
# welcome screen's one-click load reads it via _SAMPLE_DIR, which resolves
# inside _MEIPASS when frozen — it must be bundled or the sample is "不可用".
datas += [("../coworker/data/samples", "coworker/data/samples")]

# B3 official vertical judgment packs (coworker/data/packs/*.json): kdna_packs
# resolves _PACK_DIR inside _MEIPASS when frozen — bundle them or pack install
# is "不可用" in the desktop build.
datas += [("../coworker/data/packs", "coworker/data/packs")]

# C3 full judgment library (coworker/data/library/*.json): the content layer,
# loaded by the same kdna_packs loaders — bundle it with the packs.
datas += [("../coworker/data/library", "coworker/data/library")]

# F4 protected judgment host (coworker/tools/kdna_protection_host.js): the
# backend runs it as the only protected read/create/revise path. Bundle it or
# the desktop build must fail closed with KDNA_PROTECTION_TOOLCHAIN_UNAVAILABLE.
datas += [
    ("../coworker/tools/kdna_protection_host.js", "coworker/tools"),
    # The host is CommonJS. Without a nearby package.json, Node walks up from
    # the build tree and may find a parent "type": "module" manifest (notably a
    # macOS app built under surfaces/gui), then refuses every `require`.
    ("../coworker/tools/package.json", "coworker/tools"),
]

# F4-2b1 native runtime bundle: a pinned Node binary + CLI/core/read tree,
# staged by packaging/stage_kdna_native.py. The packaged app resolves this
# under _MEIPASS/kdna-native and never relies on PATH or ~/.kdnawork.
NATIVE_BUNDLE = os.environ.get("COWORKER_KDNA_NATIVE_BUNDLE")
NATIVE_BUNDLE_REQUIRED = os.environ.get("COWORKER_KDNA_NATIVE_REQUIRED") == "1" or (
    sys.platform == "darwin" and bool(os.environ.get("APPLE_SIGNING_IDENTITY"))
)
if NATIVE_BUNDLE:
    stage = runpy.run_path(os.path.join(PACKAGING, "stage_kdna_native.py"))
    NATIVE_BUNDLE = str(stage["verify_bundle"](Path(NATIVE_BUNDLE)))
    NODE_NAME = "node.exe" if os.name == "nt" else "node"
    datas += [
        (os.path.join(NATIVE_BUNDLE, "node_modules"), "kdna-native/node_modules"),
        (os.path.join(NATIVE_BUNDLE, "manifest.json"), "kdna-native"),
    ]
    licenses = os.path.join(NATIVE_BUNDLE, "licenses")
    if os.path.isdir(licenses):
        datas += [(licenses, "kdna-native/licenses")]
    binaries += [(os.path.join(NATIVE_BUNDLE, "bin", NODE_NAME), "kdna-native/bin")]
elif NATIVE_BUNDLE_REQUIRED:
    raise SystemExit("KDNA_NATIVE_BUNDLE_REQUIRED: set COWORKER_KDNA_NATIVE_BUNDLE to a verified staged runtime")

# Vendored KDNA Python SDK: installed editable in the dev venv, whose
# __editable__ shim PyInstaller cannot follow — collect from the source tree
# explicitly (schemas under kdna/core/_schemas ride along as data).
for pkg in ("kdna",):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

for pkg in ("coworker", "aisuite", "mcp", "ddgs", "croniter", "docstring_parser"):
    hiddenimports += collect_submodules(pkg)

if not INCLUDE_EXPERIMENTAL:
    hiddenimports = [
        m for m in hiddenimports if not m.startswith("coworker.connectors.experimental")
    ]

# `websockets` powers the managed Slack relay client (relay_client.py). It is
# lazy-imported inside a function, so PyInstaller's static analysis misses it —
# collect it explicitly or the packaged relay adapter fails to open its socket.
# `pypdf`/`pypdfium2` are lazy-imported the same way (pdf_support.py) — and pypdfium2
# carries the libpdfium binary, which collect_all is what actually stages.
# Office generation stack (`openpyxl`, `docx`, `pptx`, `PIL`, `reportlab`, plus transitive
# `et_xmlfile` / `lxml`) is lazy-imported by `tools/office_docs.py` and ships
# templates/XML assets/compiled C extensions that require `collect_all`.
for pkg in (
    "uvicorn",
    "certifi",
    "anyio",
    "websockets",
    "pypdf",
    "pypdfium2",
    "openpyxl",
    "et_xmlfile",
    "docx",
    "pptx",
    "lxml",
    "PIL",
    "reportlab",
):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# `keyring` (login-wall token vault, account_wall.py) discovers its OS backend
# through importlib-metadata entry points — invisible to static analysis.
# Bundle the backends AND the dist metadata, or the frozen app finds "no
# recommended backend" and the loopback callback 500s after a good sign-in.
try:
    d, b, h = collect_all("keyring")
    datas += d
    binaries += b
    hiddenimports += h
    hiddenimports += collect_submodules("keyring.backends")
    datas += copy_metadata("keyring")
except Exception:
    pass

# Windows has no system tz database; tzdata ships the zoneinfo files the scheduler needs.
if IS_WINDOWS:
    try:
        d, b, h = collect_all("tzdata")
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

# [bedrock] extra — boto3 is lazy-imported (bedrock_provider.py) so static analysis
# misses it, and botocore's service-model JSON data dir only ships via collect_all.
for pkg in ("boto3", "botocore"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

# LGPL-3.0-only `telegram` (`python-telegram-bot`) is permanently excluded from
# all PyInstaller bundles so official binaries stay Apache-2.0 / MIT / BSD clean.
# Users who want Telegram inbound polling install the optional `messaging` extra
# in a source checkout (`pip install -e ".[messaging]"`).
messaging_packages = ("slack_bolt",)
for pkg in messaging_packages:
    try:
        hiddenimports += collect_submodules(pkg)
    except Exception:
        pass

package_notices = runpy.run_path(os.path.join(PACKAGING, "check_macos_invitation.py"))
for distribution in package_notices["LICENSE_DISTRIBUTIONS"]:
    try:
        datas.extend(package_notices["wheel_license_data"](distribution))
    except PackageNotFoundError:
        pass  # The macOS artifact check requires a notice when the wheel is bundled.
if sys.platform == "darwin":
    datas.append(package_notices["cpython_license_data"]())

a = Analysis(
    [os.path.join(PACKAGING, "server_entry.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "PyQt5", "PySide6", "telegram"]
    + ([] if INCLUDE_EXPERIMENTAL else ["coworker.connectors.experimental"]),
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="kdna-work-server",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    # Console on every OS: a windowed build nulls stdout/stderr and hangs uvicorn. The Tauri
    # shell hides the window on Windows via CREATE_NO_WINDOW when spawning the sidecar.
    console=True,
    # target_arch left unset → PyInstaller builds for the host architecture.
)
# Onedir: dist/kdna-work-server/{kdna-work-server[.exe], _internal/}. The build scripts stage
# this whole folder into src-tauri/binaries/sidecar/ for Tauri's `resources` bundling.
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="kdna-work-server",
)
