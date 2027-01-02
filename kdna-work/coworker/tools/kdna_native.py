"""KDNA CLI adapter for explicitly bound native toolchains.

The adapter binds one explicit JavaScript entry:

* ``COWORKER_KDNA_CLI_JS`` when set (authoritative; an invalid value never falls
  back to the app-private default), otherwise
* the bundled/app-private ``kdna-native`` tree (``_MEIPASS`` when frozen,
  ``~/.kdnawork/kdna-native`` otherwise).

The bundled/app-private runtime stays strictly pinned to ``CLI_VERSION`` /
``CORE_VERSION`` / ``READ_VERSION`` and verifies staged SHA-256 manifest pins
when present (and always when frozen). An explicit ``COWORKER_KDNA_CLI_JS``
entry allows compatible same-major SemVer CLI/Core/Read updates
(``>=MIN_COMPAT_*`` within the same major line, gated on
``REQUIRED_CONTAINER_VERSION`` and ``REQUIRED_READ_CONTRACT`` via
``public-contract-binding.json``) plus verified legacy explicit bindings.
Node is resolved explicitly: ``COWORKER_KDNA_NODE``
> bundled/app-private node > a source-checkout ``which`` fallback (never in a
packaged/frozen app). There is no CLI PATH probe and no ``npx --yes``.

Read results preserve the public channel shape:

``read_envelope | admission_rejection | no_body_control | transport_failure``

``ok`` is true only for ``read_envelope`` with status ``ready`` or
``catalog_only``. The process exit status is recorded, but is never used alone
as the semantic result. CLI stdout is never truncated: a response over the
explicit byte ceiling fails closed with ``KDNA_CLI_OUTPUT_LIMIT`` instead of
returning a partial JSON prefix.
"""

from __future__ import annotations

import atexit
import errno
import hashlib
import json
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

CLI_PACKAGE = "@aikdna/kdna-cli"
CORE_PACKAGE = "@aikdna/kdna-core"
READ_PACKAGE = "@aikdna/kdna-read"
CLI_VERSION = "0.50.0"
CORE_VERSION = "0.39.3"
READ_VERSION = "0.16.0"

# Minimum compatible versions within the same major line for explicit external
# (`COWORKER_KDNA_CLI_JS`) bindings — matches `@aikdna/kdna-mcp-server`
# (`read-session.mjs`) so minor/patch releases (e.g. 0.50.0 / 0.16.0) work cleanly
# while `public-contract-binding.json` enforces Container 0.6.0 & Read contract
# compatibility and bundled/app-private runtimes stay strictly pinned and SHA-256 verified.
MIN_COMPAT_CLI_VERSION = "0.49.0"
MIN_COMPAT_CORE_VERSION = "0.39.0"
MIN_COMPAT_READ_VERSION = "0.15.0"
REQUIRED_CONTAINER_VERSION = "0.6.0"
REQUIRED_READ_CONTRACT = "kdna.read/0.7.0-candidate"
_SEMVER_STABLE_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_BUNDLE_FORMAT = "kdna-work.native-bundle/1"
_PINS_FORMAT = "kdna-work.native-pins/1"

# The third value is the limit for one-shot exact reads. The pinned CLI sends
# a catalog-ordered selection through Read; its disclosure budget still applies.
_PINNED_CLI_COMPANIONS = (CORE_VERSION, READ_VERSION, None)
# Legacy and known-good companion mappings for explicit COWORKER_KDNA_CLI_JS bindings.
_EXPLICIT_CLI_COMPANIONS = {
    "0.50.0": ("0.39.3", "0.16.0", None),
    "0.49.2": ("0.39.2", "0.15.2", None),
    "0.48.1": ("0.38.1", "0.14.1", None),
    "0.48.0": ("0.38.0", "0.14.0", None),
    "0.47.12": ("0.37.18", "0.13.12", None),
    "0.47.11": ("0.37.17", "0.13.11", None),
    "0.47.10": ("0.37.17", "0.13.11", None),
    "0.47.9": ("0.37.17", "0.13.11", None),
    "0.47.8": ("0.37.17", "0.13.11", None),
    "0.47.7": ("0.37.16", "0.13.10", None),
    "0.47.5": ("0.37.15", "0.13.9", None),
    "0.47.2": ("0.37.13", "0.13.7", None),
    "0.47.1": ("0.37.12", "0.13.6", None),
    "0.46.0": ("0.37.11", "0.13.5", None),
    "0.43.2": ("0.37.9", "0.13.3", 1),
}

ENV_CLI_JS = "COWORKER_KDNA_CLI_JS"
ENV_NODE = "COWORKER_KDNA_NODE"


def native_root() -> Path:
    """The one native bundle root: app resource when frozen, user state otherwise."""
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", None)
        if base:
            return Path(base) / "kdna-native"
    return Path.home() / ".kdnawork" / "kdna-native"


DEFAULT_CLI_JS = (
    native_root()
    / "node_modules"
    / "@aikdna"
    / "kdna-cli"
    / "src"
    / "cli.js"
)
DEFAULT_NODE_CANDIDATES = (
    native_root() / "bin" / "node",
    native_root() / "bin" / "node.exe",
    native_root() / "node",
    native_root() / "node.exe",
)

#: The complete final envelope for this contract is ~200 KB; 25 MiB matches the
#: CLI's own regular-file ingress limit and leaves room for whole_asset reads.
MAX_JSON_BYTES = 25 * 1024 * 1024
MAX_STDERR_BYTES = 1024 * 1024
#: Unified native client single-file `.kdna` ceiling (16 MiB).
MAX_ASSET_FILE_BYTES = 16 * 1024 * 1024
_DARWIN_SYSTEM_SYMLINKS = {
    "/tmp": "private/tmp",
    "/var": "private/var",
    "/etc": "private/etc",
}
DEFAULT_TIMEOUT = 120

READ_CHANNELS = (
    "read_envelope",
    "admission_rejection",
    "no_body_control",
    "transport_failure",
)
READ_MODES = ("catalog", "overview", "whole_asset", "exact_selection")
READ_VIEWS = ("raw", "full", "body")
BUDGET_STRATEGIES = ("strict", "degrade")

#: Environment keys passed to the CLI. Work credentials are deliberately absent:
#: the native read/create/source commands need no provider key or Work token.
_CLI_ENV_KEYS = ("HOME", "PATH", "TMPDIR", "LANG", "LC_ALL", "TZ")


class KdnaNativeError(Exception):
    """A structured adapter failure (unavailable entry, version drift, output limit)."""

    def __init__(self, code: str, message: str, detail: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "error": self.code,
            "message": self.message,
            "detail": self.detail,
        }


# --------------------------------------------------------------------------- #
# Fixed artifact entry
# --------------------------------------------------------------------------- #

def _read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _package_json(package_root: Path, package: str, label: str) -> tuple[Path, dict[str, Any]]:
    path = package_root / "package.json"
    manifest = _read_json(path)
    if manifest is None:
        raise KdnaNativeError(
            "KDNA_CLI_VERSION_MISMATCH",
            f"{label} package manifest is missing or unreadable",
            {"expected": label, "path": str(path)},
        )
    return path, manifest


def _find_package(cli_dir: Path, package: str, label: str) -> tuple[Path, dict[str, Any]]:
    """Locate the companion in the same order as Node resolves imports."""
    node_modules = cli_dir.parent.parent
    for root in (cli_dir / "node_modules", node_modules):
        candidate = root / package
        if candidate.is_dir():
            return _package_json(candidate, package, label)
    raise KdnaNativeError(
        "KDNA_CLI_VERSION_MISMATCH",
        f"{label} package is not installed beside the CLI",
        {"expected": label, "cli_dir": str(cli_dir)},
    )


def parse_stable_semver(version: Any) -> Optional[tuple[int, int, int]]:
    """Parse a strict stable MAJOR.MINOR.PATCH string into an integer triple, or None."""
    if not isinstance(version, str):
        return None
    match = _SEMVER_STABLE_RE.match(version)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def is_compatible_semver(actual: Any, minimum: str) -> bool:
    """Return True iff ``actual`` is a stable semver on the same major line as ``minimum`` and >= ``minimum``."""
    a = parse_stable_semver(actual)
    m = parse_stable_semver(minimum)
    if a is None or m is None:
        return False
    return a[0] == m[0] and (a[1], a[2]) >= (m[1], m[2])


def is_compatible_same_minor(actual: Any, minimum: str) -> bool:
    """Backward-compatible alias delegating to same-major SemVer ``>= minimum`` check."""
    return is_compatible_semver(actual, minimum)


def cli_supports_050_flags(cli_version: Any) -> bool:
    """Return True when the resolved CLI supports 0.50.0 flags (--cache-stable, --wire-dedup, --batch-json, --max-brake-hops)."""
    parsed = parse_stable_semver(cli_version)
    return parsed is not None and parsed >= (0, 50, 0)


def _compat_range_label(minimum: str) -> str:
    m = parse_stable_semver(minimum)
    if m is None:
        return minimum
    return f">={minimum},<{m[0] + 1}.0.0"


def _same_minor_range_label(minimum: str) -> str:
    return _compat_range_label(minimum)


def _check_version(
    manifest: dict[str, Any], package: str, expected: str, path: Path
) -> str:
    found = manifest.get("version")
    name = manifest.get("name")
    if name != package or found != expected:
        raise KdnaNativeError(
            "KDNA_CLI_VERSION_MISMATCH",
            f"{package} must be {expected} (found {name!r} {found!r})",
            {"package": package, "expected": expected, "found": found, "path": str(path)},
        )
    return str(found)


def _check_compatible_version(
    manifest: dict[str, Any], package: str, minimum: str, path: Path
) -> str:
    found = manifest.get("version")
    name = manifest.get("name")
    if name != package or not is_compatible_semver(found, minimum):
        expected_range = _compat_range_label(minimum)
        raise KdnaNativeError(
            "KDNA_CLI_VERSION_MISMATCH",
            f"{package} must satisfy {expected_range} (found {name!r} {found!r})",
            {"package": package, "expected": expected_range, "found": found, "path": str(path)},
        )
    return str(found)


def _file_sha256(
    path: Path,
    *,
    max_bytes: Optional[int] = None,
    nofollow: bool = False,
) -> str:
    digest = hashlib.sha256()
    if nofollow and hasattr(os, "O_NOFOLLOW"):
        try:
            fd = os.open(os.fspath(path), os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise KdnaNativeError(
                    "KDNA_PATH_SYMLINK_REFUSED",
                    f"Refusing symlink asset path: {path}",
                    {"path": str(path)},
                ) from exc
            raise
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise KdnaNativeError(
                    "KDNA_PATH_INVALID",
                    f"Asset path must be a regular file: {path}",
                    {"path": str(path)},
                )
            if max_bytes is not None and st.st_size > max_bytes:
                raise KdnaNativeError(
                    "KDNA_ASSET_TOO_LARGE",
                    f"Asset file exceeds {max_bytes} byte limit ({st.st_size} bytes).",
                    {"path": str(path), "size_bytes": st.st_size, "limit_bytes": max_bytes},
                )
        except BaseException:
            os.close(fd)
            raise
        total = 0
        with os.fdopen(fd, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise KdnaNativeError(
                        "KDNA_ASSET_TOO_LARGE",
                        f"Asset file exceeds {max_bytes} byte limit.",
                        {"path": str(path), "limit_bytes": max_bytes},
                    )
                digest.update(chunk)
        return "sha256:" + digest.hexdigest()

    total = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                raise KdnaNativeError(
                    "KDNA_ASSET_TOO_LARGE",
                    f"Asset file exceeds {max_bytes} byte limit.",
                    {"path": str(path), "limit_bytes": max_bytes},
                )
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _verify_public_contract_binding(
    cli_dir: Path,
    cli_version: str,
    core_version: str,
    read_version: str,
    *,
    require_present: bool = False,
) -> None:
    """Verify ``public-contract-binding.json`` (mandatory fail-closed on SemVer external bindings)."""
    binding_path = cli_dir / "public-contract-binding.json"
    if not binding_path.is_file():
        if not require_present:
            return
        raise KdnaNativeError(
            "KDNA_CLI_CONTRACT_MISMATCH",
            "CLI public-contract-binding.json is required for SemVer-compatible external CLI bindings",
            {
                "package": CLI_PACKAGE,
                "cli_version": cli_version,
                "core_version": core_version,
                "read_version": read_version,
                "path": str(binding_path),
            },
        )
    binding = _read_json(binding_path)
    impl = binding.get("implementation") if isinstance(binding, dict) else None
    tup = binding.get("tuple") if isinstance(binding, dict) else None
    acc_core = binding.get("accepted_core") if isinstance(binding, dict) else None
    acc_read = binding.get("accepted_read") if isinstance(binding, dict) else None
    if (
        not isinstance(binding, dict)
        or not isinstance(impl, dict)
        or not isinstance(tup, dict)
        or not isinstance(acc_core, dict)
        or not isinstance(acc_read, dict)
        or impl.get("name") != CLI_PACKAGE
        or impl.get("version") != cli_version
        or tup.get("container") != REQUIRED_CONTAINER_VERSION
        or tup.get("read") != REQUIRED_READ_CONTRACT
        or acc_core.get("version") != core_version
        or acc_read.get("version") != read_version
    ):
        raise KdnaNativeError(
            "KDNA_CLI_VERSION_MISMATCH",
            "CLI public-contract-binding.json does not match installed CLI/Core/Read versions or contract tuple",
            {
                "package": CLI_PACKAGE,
                "cli_version": cli_version,
                "core_version": core_version,
                "read_version": read_version,
                "path": str(binding_path),
            },
        )


def _verify_bundled_manifest(
    cli_dir: Path, cli_path: Path, core_path: Path, read_path: Path
) -> None:
    """Verify SHA-256 manifest pins for the bundled/staged ``app-private`` runtime.

    Enforced whenever a staged ``manifest.json`` is present next to ``node_modules``
    and unconditionally when running inside a frozen/packaged app bundle.
    """
    bundle_root = cli_dir.parent.parent.parent
    manifest_path = bundle_root / "manifest.json"
    is_frozen = bool(getattr(sys, "frozen", False))
    if not manifest_path.is_file():
        if not is_frozen:
            return
        raise KdnaNativeError(
            "KDNA_CLI_INTEGRITY_MISMATCH",
            "bundled KDNA runtime is missing its verified stage manifest",
            {"path": str(manifest_path)},
        )
    manifest = _read_json(manifest_path)
    if (
        manifest is None
        or manifest.get("format") != _BUNDLE_FORMAT
        or manifest.get("pins_format") != _PINS_FORMAT
        or manifest.get("pins_verified") is not True
        or manifest.get("cli_version") != CLI_VERSION
        or manifest.get("core_version") != CORE_VERSION
        or manifest.get("read_version") != READ_VERSION
    ):
        raise KdnaNativeError(
            "KDNA_CLI_INTEGRITY_MISMATCH",
            "bundled KDNA runtime stage manifest is invalid or unverified",
            {"path": str(manifest_path)},
        )
    binding_path = cli_dir / "public-contract-binding.json"
    checks = (
        ("cli_manifest_sha256", cli_path),
        ("core_manifest_sha256", core_path),
        ("read_manifest_sha256", read_path),
        ("binding_sha256", binding_path),
    )
    for field, target in checks:
        expected_hash = manifest.get(field)
        if not isinstance(expected_hash, str) or not expected_hash.startswith("sha256:"):
            raise KdnaNativeError(
                "KDNA_CLI_INTEGRITY_MISMATCH",
                f"bundled KDNA runtime manifest is missing {field}",
                {"field": field, "path": str(manifest_path)},
            )
        try:
            observed_hash = _file_sha256(target)
        except OSError as exc:
            raise KdnaNativeError(
                "KDNA_CLI_INTEGRITY_MISMATCH",
                f"bundled KDNA runtime file is unreadable ({field})",
                {"field": field, "path": str(target)},
            ) from exc
        if observed_hash != expected_hash:
            raise KdnaNativeError(
                "KDNA_CLI_INTEGRITY_MISMATCH",
                f"bundled KDNA runtime SHA-256 mismatch for {field}",
                {
                    "field": field,
                    "expected": expected_hash,
                    "observed": observed_hash,
                    "path": str(target),
                },
            )


def _resolve_node() -> tuple[str, str]:
    """Resolve the Node runtime explicitly: env > bundled/app-private > dev PATH.

    A packaged app (``sys.frozen``) never falls back to PATH. A source checkout
    keeps the old ``which("node")`` convenience for development and tests.
    """
    env_value = os.environ.get(ENV_NODE)
    if env_value:
        candidate = Path(env_value).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate), "env"
        raise KdnaNativeError(
            "KDNA_NODE_UNAVAILABLE",
            f"{ENV_NODE} does not point at an executable Node.js runtime",
            {"required": ">=22", "source": "env", "env": ENV_NODE},
        )
    for candidate in DEFAULT_NODE_CANDIDATES:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate), "bundled"
    if not getattr(sys, "frozen", False):
        found = shutil.which("node")
        if found:
            return found, "dev-path"
    raise KdnaNativeError(
        "KDNA_NODE_UNAVAILABLE",
        "no explicit or bundled Node.js runtime is available",
        {"required": ">=22", "env": ENV_NODE, "bundled": True},
    )


def resolve_cli() -> dict[str, Any]:
    """Resolve and verify the one explicit CLI entry and Node runtime."""
    env_value = os.environ.get(ENV_CLI_JS)
    if env_value:
        cli_js = Path(env_value).expanduser()
        source = "env"
        if not cli_js.is_file():
            raise KdnaNativeError(
                "KDNA_CLI_UNAVAILABLE",
                f"{ENV_CLI_JS} does not point at a CLI entry file",
                {"path": str(cli_js), "source": source},
            )
    else:
        cli_js = DEFAULT_CLI_JS
        source = "app-private"
        if not cli_js.is_file():
            raise KdnaNativeError(
                "KDNA_CLI_UNAVAILABLE",
                "no explicit KDNA CLI entry is configured",
                {"path": str(cli_js), "source": source, "env": ENV_CLI_JS},
            )

    cli_dir = cli_js.parent.parent
    cli_path, cli_manifest = _package_json(cli_dir, CLI_PACKAGE, CLI_PACKAGE)
    cli_version = cli_manifest.get("version")
    if source == "app-private":
        cli_version = _check_version(cli_manifest, CLI_PACKAGE, CLI_VERSION, cli_path)
        expected_core, expected_read, max_judgment_ids = _PINNED_CLI_COMPANIONS
        core_path, core_manifest = _find_package(cli_dir, CORE_PACKAGE, CORE_PACKAGE)
        core_version = _check_version(core_manifest, CORE_PACKAGE, expected_core, core_path)
        read_path, read_manifest = _find_package(cli_dir, READ_PACKAGE, READ_PACKAGE)
        read_version = _check_version(read_manifest, READ_PACKAGE, expected_read, read_path)
        _verify_public_contract_binding(cli_dir, cli_version, core_version, read_version)
        _verify_bundled_manifest(cli_dir, cli_path, core_path, read_path)
    else:
        if cli_manifest.get("name") != CLI_PACKAGE or not isinstance(cli_version, str):
            expected_range = _compat_range_label(MIN_COMPAT_CLI_VERSION)
            raise KdnaNativeError(
                "KDNA_CLI_VERSION_MISMATCH",
                f"{CLI_PACKAGE} must satisfy {expected_range} (found {cli_manifest.get('name')!r} {cli_version!r})",
                {"package": CLI_PACKAGE, "expected": expected_range, "found": cli_version, "path": str(cli_path)},
            )
        if is_compatible_semver(cli_version, MIN_COMPAT_CLI_VERSION):
            core_path, core_manifest = _find_package(cli_dir, CORE_PACKAGE, CORE_PACKAGE)
            core_version = _check_compatible_version(
                core_manifest, CORE_PACKAGE, MIN_COMPAT_CORE_VERSION, core_path
            )
            read_path, read_manifest = _find_package(cli_dir, READ_PACKAGE, READ_PACKAGE)
            read_version = _check_compatible_version(
                read_manifest, READ_PACKAGE, MIN_COMPAT_READ_VERSION, read_path
            )
            _verify_public_contract_binding(
                cli_dir, cli_version, core_version, read_version, require_present=True
            )
            max_judgment_ids = None
        elif cli_version in _EXPLICIT_CLI_COMPANIONS:
            expected_core, expected_read, max_judgment_ids = _EXPLICIT_CLI_COMPANIONS[cli_version]
            core_path, core_manifest = _find_package(cli_dir, CORE_PACKAGE, CORE_PACKAGE)
            core_version = _check_version(core_manifest, CORE_PACKAGE, expected_core, core_path)
            read_path, read_manifest = _find_package(cli_dir, READ_PACKAGE, READ_PACKAGE)
            read_version = _check_version(read_manifest, READ_PACKAGE, expected_read, read_path)
        else:
            expected_range = _compat_range_label(MIN_COMPAT_CLI_VERSION)
            raise KdnaNativeError(
                "KDNA_CLI_VERSION_MISMATCH",
                f"{CLI_PACKAGE} must satisfy {expected_range} (found {cli_version!r})",
                {"package": CLI_PACKAGE, "expected": expected_range, "found": cli_version, "path": str(cli_path)},
            )

    node, node_source = _resolve_node()

    return {
        "js": str(cli_js),
        "cli_dir": str(cli_dir),
        "cli_version": cli_version,
        "core_version": core_version,
        "read_version": read_version,
        "max_judgment_ids": max_judgment_ids,
        "cli_package": str(cli_path),
        "core_package": str(core_path),
        "read_package": str(read_path),
        "node": node,
        "node_source": node_source,
        "source": source,
    }


def binding_versions(binding: dict[str, Any]) -> dict[str, Any]:
    """Component version metadata for a resolved native KDNA CLI binding."""
    return {
        "cli_package": CLI_PACKAGE,
        "cli_version": binding.get("cli_version"),
        "core_package": CORE_PACKAGE,
        "core_version": binding.get("core_version"),
        "read_package": READ_PACKAGE,
        "read_version": binding.get("read_version"),
        "source": binding.get("source"),
        "node_source": binding.get("node_source"),
    }


def status() -> dict[str, Any]:
    """Read-only binding status for diagnostics (no CLI invocation)."""
    try:
        binding = resolve_cli()
    except KdnaNativeError as exc:
        return exc.as_dict()
    return {"ok": True, **binding, "versions": binding_versions(binding)}


# --------------------------------------------------------------------------- #
# Process runner
# --------------------------------------------------------------------------- #

def _cli_env(extra_env: Optional[dict[str, str]] = None) -> dict[str, str]:
    env = {key: os.environ[key] for key in _CLI_ENV_KEYS if key in os.environ}
    if extra_env:
        for key, value in extra_env.items():
            if isinstance(key, str) and key and isinstance(value, str):
                env[key] = value
    return env


class _PasswordTransport:
    """Manage safe password delivery to the CLI via POSIX ``--password-fd`` pipes.

    On POSIX (macOS/Linux), direct ``passphrase`` strings are written into an
    anonymous ``os.pipe()`` and inherited exclusively via ``pass_fds`` with
    ``--password-fd <fd>`` — keeping passphrases completely out of ``argv``,
    process environments (``/proc/<pid>/environ`` / ``ps eww``), and disk.
    On Windows (where ``pass_fds`` is unavailable), falls back to an isolated
    ``--password-env`` child environment variable.
    """

    def __init__(self) -> None:
        self.flags: list[str] = []
        self.extra_env: dict[str, str] = {}
        self._read_fds: list[int] = []

    @property
    def pass_fds(self) -> tuple[int, ...]:
        return tuple(self._read_fds)

    def add(
        self,
        *,
        flag_prefix: str = "--password",
        env_var_default: str = "KDNA_NATIVE_PASSPHRASE",
        passphrase: Optional[str] = None,
        password_env: Optional[str] = None,
        password_file: Optional[str] = None,
        workspace: Optional[str] = None,
    ) -> None:
        provided = sum(
            1 for value in (passphrase, password_env, password_file) if value is not None
        )
        if provided > 1:
            raise KdnaNativeError(
                "KDNA_PASSWORD_SOURCE_AMBIGUOUS",
                "Specify at most one password source (passphrase, password_env, or password_file).",
            )
        if passphrase is not None:
            if not isinstance(passphrase, str) or not passphrase or "\x00" in passphrase:
                raise KdnaNativeError(
                    "KDNA_PASSWORD_INVALID",
                    "Passphrase must be a non-empty string without NUL bytes.",
                )
            if os.name != "nt":
                r_fd, w_fd = os.pipe()
                try:
                    # CLI strips one trailing newline on --password-fd; append '\n'
                    # so even passphrases ending in '\n' round-trip verbatim.
                    data = (passphrase + "\n").encode("utf-8")
                    view = memoryview(data)
                    written = 0
                    while written < len(data):
                        written += os.write(w_fd, view[written:])
                except BaseException:
                    try:
                        os.close(r_fd)
                    except OSError:
                        pass
                    raise
                finally:
                    try:
                        os.close(w_fd)
                    except OSError:
                        pass
                self._read_fds.append(r_fd)
                self.flags.extend([f"{flag_prefix}-fd", str(r_fd)])
                return
            self.flags.extend([f"{flag_prefix}-env", env_var_default])
            self.extra_env[env_var_default] = passphrase
            return
        if password_env is not None:
            if (
                not isinstance(password_env, str)
                or not password_env.strip()
                or password_env.startswith("-")
                or "\x00" in password_env
            ):
                raise KdnaNativeError(
                    "KDNA_PASSWORD_INVALID",
                    "password_env must be a valid environment variable name.",
                )
            value = os.environ.get(password_env)
            if value is None:
                raise KdnaNativeError(
                    "KDNA_PASSWORD_REQUIRED",
                    f"Environment variable {password_env} is not set.",
                )
            self.flags.extend([f"{flag_prefix}-env", password_env])
            self.extra_env[password_env] = value
            return
        if password_file is not None:
            try:
                abs_file = _abs(workspace, password_file)
            except (ValueError, OSError) as exc:
                raise KdnaNativeError("KDNA_PATH_INVALID", str(exc)) from exc
            self.flags.extend([f"{flag_prefix}-file", abs_file])

    def close(self) -> None:
        fds = list(self._read_fds)
        self._read_fds.clear()
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass

    def __enter__(self) -> "_PasswordTransport":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def _password_flags(
    *,
    flag_prefix: str = "--password",
    env_var_default: str = "KDNA_NATIVE_PASSPHRASE",
    passphrase: Optional[str] = None,
    password_env: Optional[str] = None,
    password_file: Optional[str] = None,
    workspace: Optional[str] = None,
) -> tuple[list[str], dict[str, str]]:
    """Build safe password source flags without ever placing secrets in argv."""
    provided = sum(
        1 for value in (passphrase, password_env, password_file) if value is not None
    )
    if provided > 1:
        raise KdnaNativeError(
            "KDNA_PASSWORD_SOURCE_AMBIGUOUS",
            "Specify at most one password source (passphrase, password_env, or password_file).",
        )
    if passphrase is not None:
        if not isinstance(passphrase, str) or not passphrase or "\x00" in passphrase:
            raise KdnaNativeError(
                "KDNA_PASSWORD_INVALID",
                "Passphrase must be a non-empty string without NUL bytes.",
            )
        return [f"{flag_prefix}-env", env_var_default], {env_var_default: passphrase}
    if password_env is not None:
        if (
            not isinstance(password_env, str)
            or not password_env.strip()
            or password_env.startswith("-")
            or "\x00" in password_env
        ):
            raise KdnaNativeError(
                "KDNA_PASSWORD_INVALID",
                "password_env must be a valid environment variable name.",
            )
        value = os.environ.get(password_env)
        if value is None:
            raise KdnaNativeError(
                "KDNA_PASSWORD_REQUIRED",
                f"Environment variable {password_env} is not set.",
            )
        return [f"{flag_prefix}-env", password_env], {password_env: value}
    if password_file is not None:
        try:
            abs_file = _abs(workspace, password_file)
        except (ValueError, OSError) as exc:
            raise KdnaNativeError("KDNA_PATH_INVALID", str(exc)) from exc
        return [f"{flag_prefix}-file", abs_file], {}
    return [], {}


def _is_private_dir(path: str) -> bool:
    """Return True on POSIX when ``path``'s parent directory is owner-only (0o700)."""
    if os.name == "nt":
        return False
    try:
        parent = Path(path).parent
        return parent.is_dir() and stat.S_IMODE(parent.stat().st_mode) == 0o700
    except OSError:
        return False


def _enforce_private_file_mode(path: str) -> None:
    if os.name == "nt":
        return
    try:
        if Path(path).is_file():
            os.chmod(path, 0o600)
    except OSError:
        pass


def _run(
    argv: list[str],
    *,
    binding: Optional[dict[str, Any]] = None,
    stdin_text: Optional[str] = None,
    extra_env: Optional[dict[str, str]] = None,
    pass_fds: tuple[int, ...] = (),
    umask: Optional[int] = None,
    timeout: int = DEFAULT_TIMEOUT,
    max_json_bytes: int = MAX_JSON_BYTES,
) -> dict[str, Any]:
    """Run the bound CLI once. Returns a structured result; never raises for CLI failure."""
    try:
        if binding is None:
            binding = resolve_cli()
    except KdnaNativeError as exc:
        return exc.as_dict()

    versions = binding_versions(binding)
    command = [binding["node"], binding["js"], *argv]
    run_kwargs: dict[str, Any] = {
        "input": stdin_text,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "strict",
        "timeout": timeout,
        "env": _cli_env(extra_env),
    }
    if pass_fds and os.name != "nt":
        run_kwargs["pass_fds"] = pass_fds
    if umask is not None and os.name != "nt":
        run_kwargs["umask"] = umask
    try:
        proc = subprocess.run(command, **run_kwargs)
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "error": "KDNA_CLI_TIMEOUT",
            "message": f"CLI did not finish within {timeout}s",
            "argv": argv,
            "versions": versions,
        }
    except (OSError, UnicodeError) as exc:
        return {
            "ok": False,
            "error": "KDNA_CLI_EXEC_FAILED",
            "message": str(exc),
            "argv": argv,
            "versions": versions,
        }

    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    stdout_bytes = len(stdout.encode("utf-8"))
    if stdout_bytes > max_json_bytes:
        return {
            "ok": False,
            "error": "KDNA_CLI_OUTPUT_LIMIT",
            "message": (
                f"CLI stdout is {stdout_bytes} bytes, above the {max_json_bytes}-byte "
                "ceiling; no partial JSON was parsed"
            ),
            "exit_code": proc.returncode,
            "stdout_bytes": stdout_bytes,
            "stderr": stderr[:MAX_STDERR_BYTES],
            "stderr_truncated": len(stderr) > MAX_STDERR_BYTES,
            "argv": argv,
            "versions": versions,
        }

    stderr_truncated = len(stderr) > MAX_STDERR_BYTES
    return {
        "ok": True,
        "exit_code": proc.returncode,
        "stdout": stdout,
        "stderr": stderr[:MAX_STDERR_BYTES],
        "stderr_truncated": stderr_truncated,
        "argv": argv,
        "versions": versions,
    }


def _parse_json(text: str) -> Any:
    stripped = text.strip()
    if not stripped:
        raise KdnaNativeError("KDNA_CLI_OUTPUT_INVALID", "CLI produced no JSON")
    try:
        return json.loads(stripped)
    except ValueError as exc:
        raise KdnaNativeError(
            "KDNA_CLI_OUTPUT_INVALID",
            f"CLI output is not valid JSON: {exc}",
        ) from exc


def _parse_json_lines(text: str) -> list[Any]:
    values: list[Any] = []
    for line in text.splitlines():
        if line.strip():
            values.append(_parse_json(line))
    return values


# --------------------------------------------------------------------------- #
# Inspect (technical Whole admission)
# --------------------------------------------------------------------------- #

def inspect(
    asset: str,
    *,
    metadata: bool = False,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Run ``kdna inspect --json`` (optionally ``--metadata``) and keep admission evidence.

    ``inspect`` authorizes technical Whole admission; it does not emit judgment
    bodies and needs no ``--allow-read``. Passing ``metadata=True`` reads only
    the unencrypted outer ``kdna.json`` manifest (for locked containers).
    """
    try:
        abs_asset = _abs(workspace, asset)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    with _PasswordTransport() as pw:
        try:
            pw.add(passphrase=passphrase, workspace=workspace)
        except KdnaNativeError as exc:
            return exc.as_dict()
        argv = ["inspect", abs_asset]
        if metadata:
            argv.append("--metadata")
        argv.append("--json")
        argv.extend(pw.flags)
        run = _run(
            argv,
            extra_env=pw.extra_env or None,
            pass_fds=pw.pass_fds,
            timeout=timeout,
        )
    if run.get("ok") is not True:
        return run
    try:
        payload = _parse_json(run["stdout"])
    except KdnaNativeError as exc:
        exc.detail.update({"exit_code": run["exit_code"], "stderr": run["stderr"]})
        return exc.as_dict()
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "error": "KDNA_INSPECT_OUTPUT_INVALID",
            "exit_code": run["exit_code"],
            "stderr": run["stderr"],
        }
    status = payload.get("status")
    accepted_statuses = ("metadata_only", "accepted") if metadata else ("accepted",)
    digests = payload.get("digests")
    artifact_digest = None
    if isinstance(digests, dict):
        digest_a = digests.get("A")
        if isinstance(digest_a, dict) and isinstance(digest_a.get("observed"), str):
            artifact_digest = digest_a["observed"]
    out: dict[str, Any] = {
        "ok": status in accepted_statuses and run["exit_code"] == 0,
        "kind": "inspect",
        "status": status,
        "tuple": payload.get("tuple"),
        "asset": payload.get("asset"),
        "digests": digests,
        "artifact_digest": artifact_digest,
        "judgment_count": payload.get("judgment_count"),
        "verification": payload.get("verification"),
        "diagnostics": payload.get("diagnostics"),
        "exit_code": run["exit_code"],
        "stderr": run["stderr"],
        "versions": run.get("versions"),
        "raw": payload,
    }
    if "locked" in payload:
        out["locked"] = payload.get("locked")
    if "format_valid" in payload:
        out["format_valid"] = payload.get("format_valid")
    if payload.get("code"):
        out["code"] = payload.get("code")
    if payload.get("reason"):
        out["reason"] = payload.get("reason")
    if payload.get("unencrypted_manifest") is not None:
        out["unencrypted_manifest"] = payload.get("unencrypted_manifest")
    return out


def validate(
    asset: str,
    *,
    system: bool = False,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Run ``kdna validate --json`` through the pinned native CLI.

    Returns admission validity, core/interpretation states, diagnostics, optional
    ``--system`` warnings, and the resolved CLI/Core/Read component versions.
    """
    try:
        abs_asset = _abs(workspace, asset)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    with _PasswordTransport() as pw:
        try:
            pw.add(passphrase=passphrase, workspace=workspace)
        except KdnaNativeError as exc:
            return exc.as_dict()
        argv = ["validate", abs_asset, "--json"]
        if system:
            argv.append("--system")
        argv.extend(pw.flags)
        run = _run(
            argv,
            extra_env=pw.extra_env or None,
            pass_fds=pw.pass_fds,
            timeout=timeout,
        )
    if run.get("ok") is not True:
        return run
    try:
        payload = _parse_json(run["stdout"])
    except KdnaNativeError as exc:
        exc.detail.update(
            {"exit_code": run["exit_code"], "stderr": run["stderr"], "versions": run.get("versions")}
        )
        return exc.as_dict()
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "error": "KDNA_VALIDATE_OUTPUT_INVALID",
            "exit_code": run["exit_code"],
            "stderr": run["stderr"],
            "versions": run.get("versions"),
        }
    status = payload.get("status")
    ok = status == "accepted" and run["exit_code"] == 0
    out: dict[str, Any] = {
        "ok": ok,
        "kind": "validate",
        "status": status,
        "format_valid": bool(payload.get("format_valid", ok)),
        "states": payload.get("states"),
        "diagnostics": payload.get("diagnostics") or [],
        "exit_code": run["exit_code"],
        "stderr": run["stderr"],
        "versions": run.get("versions"),
        "raw": payload,
    }
    if payload.get("system") is not None:
        out["system"] = payload.get("system")
    if payload.get("code"):
        out["code"] = payload.get("code")
    if payload.get("reason"):
        out["reason"] = payload.get("reason")
    return out


# --------------------------------------------------------------------------- #
# Read contract
# --------------------------------------------------------------------------- #

def _abs(workspace: Optional[str], path: str) -> str:
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise ValueError("path must be a non-empty string without NUL bytes")
    if workspace is not None and (not isinstance(workspace, str) or "\x00" in workspace):
        raise ValueError("workspace must be a valid string without NUL bytes")
    candidate = Path(path).expanduser()
    if not candidate.is_absolute() and workspace:
        candidate = Path(workspace) / candidate
    return str(candidate.resolve())


def _selection_args(selection: Optional[dict[str, Any]]) -> list[str]:
    if not isinstance(selection, dict):
        raise KdnaNativeError(
            "KDNA_READ_SELECTION_INVALID",
            "exact_selection requires {asset_id, asset_version, judgment_ids}",
        )
    asset_id = selection.get("asset_id")
    asset_version = selection.get("asset_version")
    judgment_ids = selection.get("judgment_ids")
    if not isinstance(asset_id, str) or not asset_id:
        raise KdnaNativeError("KDNA_READ_SELECTION_INVALID", "selection.asset_id is required")
    if not isinstance(asset_version, str) or not asset_version:
        raise KdnaNativeError(
            "KDNA_READ_SELECTION_INVALID", "selection.asset_version is required"
        )
    if (
        not isinstance(judgment_ids, list)
        or not judgment_ids
        or any(not isinstance(item, str) or not item or "," in item or "\x00" in item
               for item in judgment_ids)
        or len(set(judgment_ids)) != len(judgment_ids)
    ):
        raise KdnaNativeError(
            "KDNA_READ_SELECTION_INVALID",
            "Pass each judgment ID as a separate, unique string in selection.judgment_ids.",
        )
    args = ["--asset-id", asset_id, "--asset-version", asset_version]
    for judgment_id in judgment_ids:
        args += ["--judgment-id", judgment_id]
    return args


def project_read(payload: dict[str, Any], exit_code: int, stderr: str = "") -> dict[str, Any]:
    """Project one public Read call result without inventing success."""
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "error": "KDNA_READ_CHANNEL_INVALID",
            "exit_code": exit_code,
            "stderr": stderr,
        }
    channel = payload.get("channel")
    result: dict[str, Any] = {
        "ok": False,
        "channel": channel,
        "exit_code": exit_code,
        "stderr": stderr,
    }

    # Selection failures may be bare rejections, with an envelope diagnostic
    # for asset mismatches or a CLI code for unknown IDs in a multi-selection.
    # Model-view projections (``--view body`` / ``--compact`` / ``--assets`` on
    # 0.47.1) emit structured envelopes without a ``channel`` wrapper.
    if channel is None:
        status = payload.get("status")
        overview_contract = payload.get("overview")
        compact_contract = payload.get("compact")
        wire_contract = payload.get("wire")
        multi_asset_contract = payload.get("multi_asset")
        view_contract = payload.get("view_contract")
        view_name = payload.get("view")
        attested = payload.get("attested") if isinstance(payload.get("attested"), dict) else None
        artifact_digest = (
            payload.get("artifact_digest")
            if isinstance(payload.get("artifact_digest"), str)
            else (
                attested.get("A")
                if isinstance(attested, dict) and isinstance(attested.get("A"), str)
                else None
            )
        )
        if isinstance(overview_contract, str) and overview_contract:
            ok = status in ("ready", "catalog_only") and exit_code == 0
            result.update(
                {
                    "ok": ok,
                    "kind": "overview",
                    "overview": overview_contract,
                    "status": status,
                    "asset": payload.get("asset"),
                    "artifact_digest": artifact_digest,
                    "catalog_digest": payload.get("catalog_digest"),
                    "snapshot_id": payload.get("snapshot_id"),
                    "attested": attested,
                    "trust": payload.get("trust"),
                    "counts": payload.get("counts"),
                    "sections": payload.get("sections"),
                    "catalog": payload.get("catalog"),
                    "catalog_routing_summary": payload.get("catalog_routing_summary"),
                    "boundaries": payload.get("boundaries"),
                    "conflicts": payload.get("conflicts"),
                    "misuse": payload.get("misuse"),
                    "value_order": payload.get("value_order"),
                    "truncation_diagnostic": payload.get("truncation_diagnostic"),
                    "payload": payload,
                }
            )
            if exit_code != 0:
                result["error"] = "KDNA_READ_EXIT_CHANNEL_MISMATCH"
            return result
        if isinstance(multi_asset_contract, str) and multi_asset_contract:
            ok = status in ("ready", "catalog_only") and exit_code == 0
            if "overview" in multi_asset_contract:
                multi_kind = "multi_overview"
            elif "selection" in multi_asset_contract:
                multi_kind = "multi_selection"
            else:
                multi_kind = "multi_catalog"
            result.update(
                {
                    "ok": ok,
                    "kind": multi_kind,
                    "multi_asset": multi_asset_contract,
                    "status": status,
                    "asset_count": payload.get("asset_count"),
                    "assets": payload.get("assets"),
                    "payload": payload,
                }
            )
            for opt_key in (
                "wire",
                "compact",
                "catalog_digest",
                "loaded_judgment_ids",
                "judgments",
                "declarations",
                "truncation_diagnostic",
                "truncated",
                "omitted_fields",
                "full_read_hint",
            ):
                if opt_key in payload:
                    result[opt_key] = payload.get(opt_key)
            if exit_code != 0:
                result["error"] = "KDNA_READ_EXIT_CHANNEL_MISMATCH"
            return result
        if (isinstance(compact_contract, str) and compact_contract) or (
            isinstance(wire_contract, str) and wire_contract
        ):
            ok = status in ("ready", "catalog_only") and exit_code == 0
            asset_obj = payload.get("asset")
            if asset_obj is None and isinstance(payload.get("asset_id"), str):
                asset_obj = {
                    "asset_id": payload.get("asset_id"),
                    **(
                        {"asset_version": payload.get("asset_version")}
                        if isinstance(payload.get("asset_version"), str)
                        else {}
                    ),
                }
            result.update(
                {
                    "ok": ok,
                    "kind": "compact_view",
                    "compact": compact_contract,
                    "wire": wire_contract,
                    "catalog_digest": payload.get("catalog_digest"),
                    "view_contract": view_contract,
                    "view": view_name,
                    "status": status,
                    "asset": asset_obj,
                    "artifact_digest": artifact_digest,
                    "snapshot_id": payload.get("snapshot_id"),
                    "attested": attested,
                    "trust": payload.get("trust"),
                    "trust_badge": payload.get("trust_badge"),
                    "judgments": payload.get("judgments"),
                    "related_judgments": payload.get("related_judgments"),
                    "relationships": payload.get("relationships"),
                    "reasons": payload.get("reasons"),
                    "sections": payload.get("sections"),
                    "catalog": payload.get("catalog"),
                    "catalog_routing_summary": payload.get("catalog_routing_summary"),
                    "highest_question": payload.get("highest_question"),
                    "value_order": payload.get("value_order"),
                    "deferred_counts": payload.get("deferred_counts"),
                    "loaded_judgment_ids": payload.get("loaded_judgment_ids"),
                    "declarations": payload.get("declarations"),
                    "deferred_summary": payload.get("deferred_summary"),
                    "truncation_diagnostic": payload.get("truncation_diagnostic"),
                    "truncated": payload.get("truncated"),
                    "omitted_fields": payload.get("omitted_fields"),
                    "budget": payload.get("budget"),
                    "payload": payload,
                }
            )
            if exit_code != 0:
                result["error"] = "KDNA_READ_EXIT_CHANNEL_MISMATCH"
            return result
        if (
            isinstance(view_contract, str)
            and view_contract
            and view_name in ("body", "full")
            and isinstance(payload.get("content"), dict)
        ):
            fingerprint = (
                payload.get("fingerprint") if isinstance(payload.get("fingerprint"), dict) else {}
            )
            fp_attested = fingerprint.get("attested") if isinstance(fingerprint.get("attested"), dict) else None
            fp_digest = (
                fp_attested.get("A")
                if isinstance(fp_attested, dict) and isinstance(fp_attested.get("A"), str)
                else artifact_digest
            )
            content = payload["content"]
            ok = status in ("ready", "catalog_only") and exit_code == 0
            result.update(
                {
                    "ok": ok,
                    "kind": "model_view",
                    "view_contract": view_contract,
                    "view": view_name,
                    "status": status,
                    "asset": fingerprint.get("asset"),
                    "artifact_digest": fp_digest,
                    "snapshot_id": fingerprint.get("snapshot_id"),
                    "attested": fp_attested,
                    "fingerprint": fingerprint,
                    "selection": content.get("selected"),
                    "catalog": content.get("catalog"),
                    "content": content,
                    "payload": payload,
                }
            )
            if exit_code != 0:
                result["error"] = "KDNA_READ_EXIT_CHANNEL_MISMATCH"
            return result
        diagnostic = payload.get("diagnostic")
        code = payload.get("code")
        if status == "rejected" and (isinstance(diagnostic, dict) or isinstance(code, str)):
            error = diagnostic.get("code") if isinstance(diagnostic, dict) else code
            result.update(
                {
                    "kind": "read_rejection",
                    "status": status,
                    "error": error,
                    "diagnostic": diagnostic,
                    "detail": payload.get("detail"),
                    "budget": payload.get("budget"),
                    "truncation_diagnostic": payload.get("truncation_diagnostic"),
                    "body_bytes": payload.get("body_bytes", 0),
                    "payload": payload,
                }
            )
            return result
        if status == "unavailable" or code:
            result.update(
                {
                    "kind": "unavailable",
                    "status": status,
                    "error": code,
                    "payload": payload,
                }
            )
            return result
        result["error"] = "KDNA_READ_CHANNEL_INVALID"
        result["payload"] = payload
        return result

    if channel not in READ_CHANNELS:
        result["error"] = "KDNA_READ_CHANNEL_INVALID"
        result["payload"] = payload
        return result

    if channel == "read_envelope":
        envelope = payload.get("envelope")
        if not isinstance(envelope, dict):
            result["error"] = "KDNA_READ_ENVELOPE_MISSING"
            result["payload"] = payload
            return result
        status = envelope.get("status")
        content = envelope.get("content") if isinstance(envelope.get("content"), dict) else {}
        ok = status in ("ready", "catalog_only") and exit_code == 0
        diagnostics = envelope.get("diagnostics") or []
        envelope_attested = (
            (envelope.get("receipt") or {}).get("attested")
            if isinstance(envelope.get("receipt"), dict)
            else None
        )
        envelope_digest = (
            envelope_attested.get("A")
            if isinstance(envelope_attested, dict) and isinstance(envelope_attested.get("A"), str)
            else None
        )
        result.update(
            {
                "ok": ok,
                "kind": "read_envelope",
                "status": status,
                "contract": envelope.get("contract"),
                "tuple": envelope.get("tuple"),
                "asset": envelope.get("asset"),
                "artifact_digest": envelope_digest,
                "snapshot_id": envelope.get("snapshot_id"),
                "budget": envelope.get("budget"),
                "diagnostics": diagnostics,
                "diagnostic_codes": [
                    item.get("code")
                    for item in diagnostics
                    if isinstance(item, dict) and item.get("code")
                ],
                "states": envelope.get("states"),
                "receipt": envelope.get("receipt"),
                "selection": content.get("selected"),
                "catalog": content.get("catalog"),
                "expansion_handles": content.get("expansion_handles"),
                "envelope": envelope,
            }
        )
        if status == "rejected":
            result["kind"] = "read_envelope_rejected"
        if exit_code != 0:
            result["error"] = "KDNA_READ_EXIT_CHANNEL_MISMATCH"
        return result

    key = "control" if channel == "no_body_control" else channel
    body = payload.get(key)
    result[key] = body
    result["kind"] = channel
    if isinstance(body, dict):
        if channel == "no_body_control":
            # Budget is an explicit control, not a content rejection: body_bytes=0
            # and no partial content. Keep the control code and semantic cause.
            result["status"] = body.get("code")
            result["control_code"] = body.get("code")
            result["semantic_cause"] = body.get("semantic_cause")
            result["body_bytes"] = body.get("body_bytes", 0)
        elif channel == "admission_rejection":
            result["status"] = body.get("code")
            result["admission_code"] = body.get("code")
        else:
            result["status"] = body.get("semantic_cause")
            result["transport_code"] = body.get("code")
    return result


def _section_args(section: Optional[str]) -> list[str]:
    if section is None:
        return []
    if (
        not isinstance(section, str)
        or not section.strip()
        or section.strip().startswith("-")
        or "\x00" in section
    ):
        raise KdnaNativeError(
            "KDNA_READ_SECTION_INVALID",
            "section must be a non-empty section id without NUL bytes or leading '-'",
        )
    return ["--section", section.strip()]


def read(
    asset: Optional[str] = None,
    mode: str = "catalog",
    budget: int = 1_000_000,
    *,
    selection: Optional[dict[str, Any]] = None,
    section: Optional[str] = None,
    expand_target: Optional[str] = None,
    assets: Optional[list[str]] = None,
    view: str = "raw",
    compact: bool = False,
    budget_strategy: Optional[str] = None,
    allow_read: bool = True,
    cache_stable: bool = False,
    wire_dedup: bool = False,
    max_brake_hops: Optional[int] = None,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
    max_json_bytes: Optional[int] = None,
) -> dict[str, Any]:
    """Run one Read call against the pinned native CLI and preserve its channel semantics.

    ``allow_read=True`` (default) passes ``--allow-read`` for explicit authorized reads.
    ``allow_read=False`` omits ``--allow-read`` for non-disclosing read-gate checks.
    Supports ``--mode overview`` (``kdna.read.overview/1.0.0``), ``--view body``,
    ``--compact`` (requires ``view="body"``), ``--budget-strategy strict|degrade``,
    ``--expand-target <kind>:<id>``, ``--section``, multi-asset ``--assets``, and
    version-gated ``0.50.0+`` flags (``--cache-stable``, ``--wire-dedup``, ``--max-brake-hops``).
    """
    if assets is not None:
        if asset is not None:
            return {
                "ok": False,
                "error": "KDNA_READ_ASSETS_CONFLICT",
                "message": "Pass either a single asset or assets=[...], not both.",
            }
        return read_assets(
            assets,
            mode=mode,
            budget=budget,
            compact=compact,
            budget_strategy=budget_strategy,
            allow_read=allow_read,
            cache_stable=cache_stable,
            passphrase=passphrase,
            workspace=workspace,
            timeout=timeout,
            max_json_bytes=max_json_bytes,
        )
    if not isinstance(asset, str) or not asset.strip():
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": "asset path is required"}
    if mode not in READ_MODES:
        return {"ok": False, "error": "KDNA_READ_MODE_INVALID", "mode": mode}
    if view not in READ_VIEWS:
        return {"ok": False, "error": "KDNA_READ_VIEW_INVALID", "view": view}
    if budget_strategy is not None and budget_strategy not in BUDGET_STRATEGIES:
        return {
            "ok": False,
            "error": "KDNA_READ_BUDGET_STRATEGY_INVALID",
            "budget_strategy": budget_strategy,
        }
    if compact and view != "body":
        return {
            "ok": False,
            "error": "KDNA_READ_COMPACT_REQUIRES_BODY_VIEW",
            "message": "--compact is only valid with view='body'",
            "view": view,
        }
    if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
        return {"ok": False, "error": "KDNA_READ_BUDGET_INVALID", "budget": budget}
    if max_brake_hops is not None and (
        not isinstance(max_brake_hops, int) or isinstance(max_brake_hops, bool) or max_brake_hops < 1
    ):
        return {
            "ok": False,
            "error": "KDNA_READ_MAX_BRAKE_HOPS_INVALID",
            "message": "max_brake_hops must be a positive integer (>= 1)",
            "max_brake_hops": max_brake_hops,
        }
    binding = None
    try:
        section_args = _section_args(section)
    except KdnaNativeError as exc:
        return exc.as_dict()
    expand_args: list[str] = []
    if expand_target is not None:
        if (
            not isinstance(expand_target, str)
            or not expand_target.strip()
            or expand_target.strip().startswith("-")
            or "\x00" in expand_target
        ):
            return {
                "ok": False,
                "error": "KDNA_READ_EXPAND_TARGET_INVALID",
                "message": "expand_target must be a non-empty '<kind>:<id>' string",
            }
        if selection is not None or section_args:
            return {
                "ok": False,
                "error": "KDNA_ARGUMENT_CONFLICT",
                "message": "expand_target cannot be combined with selection or section",
            }
        expand_args = ["--expand-target", expand_target.strip()]
    if expand_args:
        selection_args = []
    elif mode == "exact_selection":
        try:
            if selection is not None:
                selection_args = _selection_args(selection)
                binding = resolve_cli()
                max_ids = binding["max_judgment_ids"]
                if max_ids is not None and len(selection["judgment_ids"]) > max_ids:
                    raise KdnaNativeError(
                        "KDNA_READ_SELECTION_LIMIT",
                        "This KDNA runtime supports one judgment per exact read.",
                        {"max_judgment_ids": max_ids, "cli_version": binding["cli_version"]},
                    )
            elif section_args:
                selection_args = []
            else:
                selection_args = _selection_args(selection)
        except KdnaNativeError as exc:
            return exc.as_dict()
    else:
        if selection is not None:
            return {
                "ok": False,
                "error": "KDNA_READ_SELECTION_INVALID",
                "message": f"{mode} does not accept a selection",
            }
        if section_args:
            return {
                "ok": False,
                "error": "KDNA_READ_SECTION_INVALID",
                "message": f"{mode} does not accept --section",
            }
        selection_args = []

    wants_050_flags = bool(cache_stable) or bool(wire_dedup) or max_brake_hops is not None
    if wants_050_flags and binding is None:
        try:
            binding = resolve_cli()
        except KdnaNativeError as exc:
            return exc.as_dict()
    extra_050_flags: list[str] = []
    if wants_050_flags and binding is not None and cli_supports_050_flags(binding.get("cli_version")):
        if cache_stable and (mode == "overview" or view == "body"):
            extra_050_flags.append("--cache-stable")
        if wire_dedup and mode != "overview" and view == "body":
            extra_050_flags.append("--wire-dedup")
        if max_brake_hops is not None and mode != "overview" and view == "body":
            extra_050_flags += ["--max-brake-hops", str(max_brake_hops)]

    try:
        abs_asset = _abs(workspace, asset)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    with _PasswordTransport() as pw:
        try:
            pw.add(passphrase=passphrase, workspace=workspace)
        except KdnaNativeError as exc:
            return exc.as_dict()
        argv = ["read", abs_asset]
        if not expand_args:
            argv += ["--mode", mode]
        argv += ["--budget", str(budget)]
        if budget_strategy is not None:
            argv += ["--budget-strategy", budget_strategy]
        if allow_read:
            argv.append("--allow-read")
        if mode == "overview":
            argv += ["--format", "json"]
        else:
            argv += ["--view", view]
            if compact:
                argv.append("--compact")
            if expand_args:
                argv += ["--format", "json"]
        argv += [*extra_050_flags, *expand_args, *section_args, *selection_args, *pw.flags]
        run = _run(
            argv,
            binding=binding,
            extra_env=pw.extra_env or None,
            pass_fds=pw.pass_fds,
            timeout=timeout,
            max_json_bytes=MAX_JSON_BYTES if max_json_bytes is None else max_json_bytes,
        )
    if run.get("ok") is not True:
        return run
    try:
        payload = _parse_json(run["stdout"])
    except KdnaNativeError as exc:
        exc.detail.update(
            {"exit_code": run["exit_code"], "stderr": run["stderr"], "versions": run.get("versions")}
        )
        return exc.as_dict()
    projected = project_read(payload, run["exit_code"], run["stderr"])
    if run.get("versions"):
        projected["versions"] = run["versions"]
    return projected


def overview(
    asset: str,
    *,
    budget: int = 32_000,
    budget_strategy: str = "degrade",
    allow_read: bool = True,
    cache_stable: bool = False,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
    max_json_bytes: Optional[int] = None,
) -> dict[str, Any]:
    """Run ``kdna read <asset> --mode overview --budget-strategy degrade --format json``."""
    return read(
        asset,
        mode="overview",
        budget=budget,
        budget_strategy=budget_strategy,
        allow_read=allow_read,
        cache_stable=cache_stable,
        passphrase=passphrase,
        workspace=workspace,
        timeout=timeout,
        max_json_bytes=max_json_bytes,
    )


def expand_target(
    asset: str,
    target: str,
    *,
    budget: int = 32_000,
    budget_strategy: str = "degrade",
    allow_read: bool = True,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
    max_json_bytes: Optional[int] = None,
) -> dict[str, Any]:
    """Run ``kdna read <asset> --view body --compact --expand-target <kind>:<id>``."""
    return read(
        asset,
        mode="exact_selection",
        budget=budget,
        expand_target=target,
        view="body",
        compact=True,
        budget_strategy=budget_strategy,
        allow_read=allow_read,
        passphrase=passphrase,
        workspace=workspace,
        timeout=timeout,
        max_json_bytes=max_json_bytes,
    )


def read_assets(
    assets: list[str],
    *,
    mode: str = "catalog",
    budget: Optional[int] = None,
    compact: bool = False,
    budget_strategy: Optional[str] = None,
    allow_read: bool = True,
    cache_stable: bool = False,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
    max_json_bytes: Optional[int] = None,
) -> dict[str, Any]:
    """Run ``kdna read --assets <a,b>`` against explicitly listed ``.kdna`` files."""
    if not isinstance(assets, list) or not assets:
        return {
            "ok": False,
            "error": "KDNA_READ_ASSETS_INVALID",
            "message": "assets must be a non-empty list of .kdna paths",
        }
    if mode not in ("catalog", "overview"):
        return {
            "ok": False,
            "error": "KDNA_READ_MODE_INVALID",
            "message": "multi-asset read supports mode='catalog' or mode='overview'",
            "mode": mode,
        }
    if budget_strategy is not None and budget_strategy not in BUDGET_STRATEGIES:
        return {
            "ok": False,
            "error": "KDNA_READ_BUDGET_STRATEGY_INVALID",
            "budget_strategy": budget_strategy,
        }
    abs_assets: list[str] = []
    for item in assets:
        if not isinstance(item, str) or "," in item:
            return {
                "ok": False,
                "error": "KDNA_PATH_INVALID",
                "message": "each asset path must be a non-empty string without ','",
            }
        try:
            abs_assets.append(_abs(workspace, item))
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    binding = None
    extra_050_flags: list[str] = []
    if cache_stable:
        try:
            binding = resolve_cli()
        except KdnaNativeError as exc:
            return exc.as_dict()
        if cli_supports_050_flags(binding.get("cli_version")):
            extra_050_flags.append("--cache-stable")
    with _PasswordTransport() as pw:
        try:
            pw.add(passphrase=passphrase, workspace=workspace)
        except KdnaNativeError as exc:
            return exc.as_dict()
        argv = ["read", "--assets", ",".join(abs_assets), "--mode", mode, "--format", "json"]
        if budget is not None:
            if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
                return {"ok": False, "error": "KDNA_READ_BUDGET_INVALID", "budget": budget}
            argv += ["--budget", str(budget)]
        if budget_strategy is not None:
            argv += ["--budget-strategy", budget_strategy]
        if allow_read:
            argv.append("--allow-read")
        if compact and mode != "overview":
            argv.append("--compact")
        argv.extend(extra_050_flags)
        argv.extend(pw.flags)
        run = _run(
            argv,
            binding=binding,
            extra_env=pw.extra_env or None,
            pass_fds=pw.pass_fds,
            timeout=timeout,
            max_json_bytes=MAX_JSON_BYTES if max_json_bytes is None else max_json_bytes,
        )
    if run.get("ok") is not True:
        return run
    try:
        payload = _parse_json(run["stdout"])
    except KdnaNativeError as exc:
        exc.detail.update(
            {"exit_code": run["exit_code"], "stderr": run["stderr"], "versions": run.get("versions")}
        )
        return exc.as_dict()
    projected = project_read(payload, run["exit_code"], run["stderr"])
    if run.get("versions"):
        projected["versions"] = run["versions"]
    return projected


def read_batch(
    selections: list[dict[str, Any]],
    *,
    budget: int = 256_000,
    view: str = "body",
    compact: bool = True,
    budget_strategy: Optional[str] = "degrade",
    allow_read: bool = True,
    cache_stable: bool = True,
    wire_dedup: bool = True,
    max_brake_hops: Optional[int] = None,
    catalog_digest: Optional[str] = None,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
    max_json_bytes: Optional[int] = None,
) -> dict[str, Any]:
    """Run ``kdna read <asset...> --batch-json -`` for multi-asset exact_selection on CLI ``>= 0.50.0``."""
    if not isinstance(selections, list) or not selections:
        return {
            "ok": False,
            "error": "KDNA_READ_SELECTION_INVALID",
            "message": "selections must be a non-empty list of selection objects",
        }
    if view not in READ_VIEWS:
        return {"ok": False, "error": "KDNA_READ_VIEW_INVALID", "view": view}
    if view != "body":
        return {
            "ok": False,
            "error": "KDNA_READ_BATCH_REQUIRES_BODY_VIEW",
            "message": "--batch-json is only valid with view='body'",
            "view": view,
        }
    if budget_strategy is not None and budget_strategy not in BUDGET_STRATEGIES:
        return {
            "ok": False,
            "error": "KDNA_READ_BUDGET_STRATEGY_INVALID",
            "budget_strategy": budget_strategy,
        }
    if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
        return {"ok": False, "error": "KDNA_READ_BUDGET_INVALID", "budget": budget}
    if max_brake_hops is not None and (
        not isinstance(max_brake_hops, int) or isinstance(max_brake_hops, bool) or max_brake_hops < 1
    ):
        return {
            "ok": False,
            "error": "KDNA_READ_MAX_BRAKE_HOPS_INVALID",
            "message": "max_brake_hops must be a positive integer (>= 1)",
            "max_brake_hops": max_brake_hops,
        }

    unique_assets: list[str] = []
    seen_assets: set[str] = set()
    raw_candidates: dict[str, Path] = {}
    staged_entries: list[tuple[str, dict[str, Any]]] = []
    for item in selections:
        if not isinstance(item, dict):
            return {
                "ok": False,
                "error": "KDNA_READ_SELECTION_INVALID",
                "message": "each entry in selections must be an object",
            }
        raw_asset = item.get("asset")
        if not isinstance(raw_asset, str) or not raw_asset.strip() or "\x00" in raw_asset:
            return {
                "ok": False,
                "error": "KDNA_PATH_INVALID",
                "message": "each selection requires a non-empty asset path",
            }
        if workspace is not None and (not isinstance(workspace, str) or "\x00" in workspace):
            return {
                "ok": False,
                "error": "KDNA_PATH_INVALID",
                "message": "workspace must be a valid string without NUL bytes",
            }
        candidate = Path(raw_asset).expanduser()
        if not candidate.is_absolute():
            anchor_root = Path(workspace).expanduser() if workspace else Path.cwd()
            if not anchor_root.is_absolute():
                anchor_root = Path.cwd() / anchor_root
            candidate = anchor_root / candidate
        walk = Path(candidate.anchor) if candidate.anchor else Path("/")
        for part in candidate.parts[1:] if candidate.anchor else candidate.parts:
            walk = walk / part
            try:
                st_walk = os.lstat(walk)
            except FileNotFoundError:
                break
            except OSError as exc:
                return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
            if stat.S_ISLNK(st_walk.st_mode):
                walk_str = str(walk)
                if sys.platform == "darwin" and walk_str in _DARWIN_SYSTEM_SYMLINKS:
                    try:
                        if os.readlink(walk_str) == _DARWIN_SYSTEM_SYMLINKS[walk_str]:
                            continue
                    except OSError:
                        pass
                return {
                    "ok": False,
                    "error": "KDNA_PATH_SYMLINK_REFUSED",
                    "message": f"Refusing symlink asset path in batch read: {raw_asset}",
                    "path": walk_str,
                }
        try:
            st_leaf = os.lstat(candidate)
        except FileNotFoundError:
            st_leaf = None
        except OSError as exc:
            return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
        if st_leaf is not None:
            if stat.S_ISLNK(st_leaf.st_mode):
                return {
                    "ok": False,
                    "error": "KDNA_PATH_SYMLINK_REFUSED",
                    "message": f"Refusing symlink asset path in batch read: {raw_asset}",
                    "path": str(candidate),
                }
            if not stat.S_ISREG(st_leaf.st_mode):
                return {
                    "ok": False,
                    "error": "KDNA_PATH_INVALID",
                    "message": f"Asset path must be a regular file: {raw_asset}",
                    "path": str(candidate),
                }
            if st_leaf.st_size > MAX_ASSET_FILE_BYTES:
                return {
                    "ok": False,
                    "error": "KDNA_ASSET_TOO_LARGE",
                    "message": (
                        f"Asset file exceeds {MAX_ASSET_FILE_BYTES} byte (16 MiB) ceiling "
                        f"({st_leaf.st_size} bytes)."
                    ),
                    "size_bytes": st_leaf.st_size,
                    "limit_bytes": MAX_ASSET_FILE_BYTES,
                    "path": str(candidate),
                }
        if candidate.suffix.lower() != ".kdna":
            return {
                "ok": False,
                "error": "KDNA_PATH_INVALID",
                "message": f"Asset path must have a .kdna extension: {raw_asset}",
                "path": str(candidate),
            }
        try:
            abs_asset = str(candidate.resolve())
        except OSError as exc:
            return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
        if abs_asset not in seen_assets:
            seen_assets.add(abs_asset)
            unique_assets.append(abs_asset)
            raw_candidates[abs_asset] = candidate

        entry: dict[str, Any] = {}
        if item.get("asset_id"):
            entry["asset_id"] = str(item["asset_id"]).strip()
        if item.get("asset_version"):
            entry["asset_version"] = str(item["asset_version"]).strip()
        if item.get("artifact_digest"):
            entry["artifact_digest"] = str(item["artifact_digest"]).strip()

        raw_jids = item.get("judgment_ids")
        raw_section = item.get("section")
        raw_all = bool(item.get("all", False))
        if raw_all:
            return {
                "ok": False,
                "error": "KDNA_READ_SELECTION_INVALID",
                "message": "native --batch-json requires explicit judgment_ids or section (not all=True)",
            }
        if raw_jids is not None and raw_section is not None:
            return {
                "ok": False,
                "error": "KDNA_ARGUMENT_CONFLICT",
                "message": "each batch selection must specify either judgment_ids or section, not both",
            }
        if raw_section is not None:
            try:
                _section_args(raw_section)
            except KdnaNativeError as exc:
                return exc.as_dict()
            entry["section"] = str(raw_section).strip()
        if raw_jids is not None:
            if (
                not isinstance(raw_jids, list)
                or not raw_jids
                or any(
                    not isinstance(j, str) or not j.strip() or "," in j or "\x00" in j
                    for j in raw_jids
                )
            ):
                return {
                    "ok": False,
                    "error": "KDNA_READ_SELECTION_INVALID",
                    "message": "selection.judgment_ids must be a list of non-empty strings",
                }
            cleaned_jids = [j.strip() for j in raw_jids]
            if len(set(cleaned_jids)) != len(cleaned_jids):
                return {
                    "ok": False,
                    "error": "KDNA_READ_SELECTION_INVALID",
                    "message": "selection.judgment_ids must not contain duplicates",
                }
            entry["judgment_ids"] = cleaned_jids
        if "judgment_ids" not in entry and "section" not in entry:
            return {
                "ok": False,
                "error": "KDNA_SELECTION_REQUIRED",
                "message": "each batch selection must specify judgment_ids or section",
            }
        staged_entries.append((abs_asset, entry))

    digest_cache: dict[str, str] = {}
    cli_selections: list[dict[str, Any]] = []
    for abs_asset, entry in staged_entries:
        if len(unique_assets) > 1 and "artifact_digest" not in entry:
            if abs_asset not in digest_cache:
                candidate_path = raw_candidates[abs_asset]
                try:
                    st = os.lstat(candidate_path)
                except OSError as exc:
                    return {
                        "ok": False,
                        "error": "KDNA_PATH_INVALID",
                        "message": f"Asset file is missing or unreadable: {exc}",
                        "path": str(candidate_path),
                    }
                if stat.S_ISLNK(st.st_mode):
                    return {
                        "ok": False,
                        "error": "KDNA_PATH_SYMLINK_REFUSED",
                        "message": f"Refusing symlink asset path in batch read: {candidate_path}",
                        "path": str(candidate_path),
                    }
                if not stat.S_ISREG(st.st_mode):
                    return {
                        "ok": False,
                        "error": "KDNA_PATH_INVALID",
                        "message": f"Asset path must be a regular file: {candidate_path}",
                        "path": str(candidate_path),
                    }
                if st.st_size > MAX_ASSET_FILE_BYTES:
                    return {
                        "ok": False,
                        "error": "KDNA_ASSET_TOO_LARGE",
                        "message": (
                            f"Asset file exceeds {MAX_ASSET_FILE_BYTES} byte (16 MiB) ceiling "
                            f"({st.st_size} bytes)."
                        ),
                        "size_bytes": st.st_size,
                        "limit_bytes": MAX_ASSET_FILE_BYTES,
                        "path": str(candidate_path),
                    }
                try:
                    digest_cache[abs_asset] = _file_sha256(
                        candidate_path,
                        max_bytes=MAX_ASSET_FILE_BYTES,
                        nofollow=True,
                    )
                except KdnaNativeError as exc:
                    return exc.as_dict()
                except OSError as exc:
                    return {
                        "ok": False,
                        "error": "KDNA_PATH_INVALID",
                        "message": f"Unable to hash asset file: {exc}",
                        "path": str(candidate_path),
                    }
            entry["artifact_digest"] = digest_cache[abs_asset]
        cli_selections.append(entry)

    try:
        binding = resolve_cli()
    except KdnaNativeError as exc:
        return exc.as_dict()
    if not cli_supports_050_flags(binding.get("cli_version")):
        return {
            "ok": False,
            "error": "KDNA_BATCH_READ_UNSUPPORTED",
            "message": "native --batch-json requires @aikdna/kdna-cli >= 0.50.0",
            "cli_version": binding.get("cli_version"),
        }

    batch_payload: dict[str, Any] = {"selections": cli_selections}
    if isinstance(catalog_digest, str) and catalog_digest.strip():
        batch_payload["catalog_digest"] = catalog_digest.strip()
    batch_stdin = json.dumps(batch_payload, ensure_ascii=False, separators=(",", ":"))

    with _PasswordTransport() as pw:
        try:
            pw.add(passphrase=passphrase, workspace=workspace)
        except KdnaNativeError as exc:
            return exc.as_dict()
        argv = [
            "read",
            *unique_assets,
            "--batch-json",
            "-",
            "--mode",
            "exact_selection",
            "--budget",
            str(budget),
        ]
        if budget_strategy is not None:
            argv += ["--budget-strategy", budget_strategy]
        if allow_read:
            argv.append("--allow-read")
        argv += ["--view", view]
        if compact:
            argv.append("--compact")
        if cache_stable:
            argv.append("--cache-stable")
        if wire_dedup:
            argv.append("--wire-dedup")
        if max_brake_hops is not None:
            argv += ["--max-brake-hops", str(max_brake_hops)]
        argv.extend(pw.flags)
        run = _run(
            argv,
            binding=binding,
            stdin_text=batch_stdin,
            extra_env=pw.extra_env or None,
            pass_fds=pw.pass_fds,
            timeout=timeout,
            max_json_bytes=MAX_JSON_BYTES if max_json_bytes is None else max_json_bytes,
        )
    if run.get("ok") is not True:
        return run
    try:
        payload = _parse_json(run["stdout"])
    except KdnaNativeError as exc:
        exc.detail.update(
            {"exit_code": run["exit_code"], "stderr": run["stderr"], "versions": run.get("versions")}
        )
        return exc.as_dict()
    projected = project_read(payload, run["exit_code"], run["stderr"])
    if run.get("versions"):
        projected["versions"] = run["versions"]
    return projected


_RENDER_READ_BODY = """
const fs = require('node:fs');
const path = require('node:path');
const fromCLI = require('node:module').createRequire(path.resolve(process.argv[1]));
const { projectModelView } = fromCLI('@aikdna/kdna-read');
const { renderReadHuman } = fromCLI('./human.js');
const envelope = JSON.parse(fs.readFileSync(0, 'utf8'));
const accept = 'kdna.read.model-view/0.2.0';
const view = projectModelView({channel: 'read_envelope', envelope},
    {view: 'body', mode: 'exact_selection', accept});
if (view.view_contract !== accept || view.view !== 'body' || view.status !== 'ready') process.exit(1);
const { request_id, attested, ...fingerprint } = view.fingerprint;
// The exact read already has these bodies. Let the official renderer also show
// the authored scope, methods and qualifications of the linked judgments.
const content = {...view.content, closure: envelope.content.closure};
process.stdout.write(renderReadHuman({...view, fingerprint, content}));
"""


def render_exact_read_human(envelope: dict[str, Any]) -> Optional[str]:
    """Format an existing exact read with the pinned CLI renderer, without reopening the asset."""
    try:
        binding = resolve_cli()
        if not is_compatible_semver(binding["cli_version"], CLI_VERSION):
            return None
        proc = subprocess.run(
            [binding["node"], "-e", _RENDER_READ_BODY, binding["js"]],
            input=json.dumps(envelope, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            env=_cli_env(),
            timeout=10,
        )
    except (KdnaNativeError, OSError, UnicodeError, subprocess.TimeoutExpired):
        return None
    if proc.returncode or not proc.stdout.startswith("Read: ready [view body]\n"):
        return None
    return proc.stdout.rstrip()


def _request(
    *,
    tuple_value: dict[str, Any],
    budget: int,
    mode: str,
    selection: Optional[dict[str, Any]],
    handle: Optional[dict[str, Any]],
    request_id: Optional[str] = None,
) -> dict[str, Any]:
    """Build the six-field public session request."""
    return {
        "request_id": request_id or f"work:{uuid.uuid4()}",
        "tuple": tuple_value,
        "budget_bytes": budget,
        "mode": mode,
        "selection": selection,
        "handle": handle,
    }


class _SessionProcess:
    """One interactive CLI session with a bounded line reader."""

    def __init__(
        self,
        argv: list[str],
        timeout: int,
        max_json_bytes: int,
        *,
        binding: Optional[dict[str, Any]] = None,
        extra_env: Optional[dict[str, str]] = None,
        pass_fds: tuple[int, ...] = (),
    ) -> None:
        resolved = binding or resolve_cli()
        self.binding = resolved
        self.versions = binding_versions(resolved)
        self.timeout = timeout
        self.max_json_bytes = max_json_bytes
        self.total_bytes = 0
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "strict",
            "env": _cli_env(extra_env),
        }
        if pass_fds and os.name != "nt":
            popen_kwargs["pass_fds"] = pass_fds
        self.proc = subprocess.Popen(
            [resolved["node"], resolved["js"], *argv],
            **popen_kwargs,
        )
        self._lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def is_alive(self) -> bool:
        return self.proc.poll() is None

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def send(self, request: dict[str, Any]) -> None:
        if self.proc.stdin is None or self.proc.poll() is not None:
            raise KdnaNativeError("KDNA_CLI_SESSION_CLOSED", "session stdin is closed")
        try:
            self.proc.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except OSError as exc:
            raise KdnaNativeError("KDNA_CLI_SESSION_CLOSED", str(exc)) from exc

    def receive(self, *, reset_byte_counter: bool = False) -> dict[str, Any]:
        try:
            line = self._lines.get(timeout=self.timeout)
        except queue.Empty as exc:
            raise KdnaNativeError(
                "KDNA_CLI_TIMEOUT", f"session did not answer within {self.timeout}s"
            ) from exc
        if line is None:
            raise KdnaNativeError("KDNA_CLI_SESSION_CLOSED", "session closed before a result")
        line_bytes = len(line.encode("utf-8"))
        self.total_bytes = line_bytes if reset_byte_counter else (self.total_bytes + line_bytes)
        if self.total_bytes > self.max_json_bytes:
            raise KdnaNativeError(
                "KDNA_CLI_OUTPUT_LIMIT",
                f"session output exceeded {self.max_json_bytes} bytes",
            )
        try:
            payload = _parse_json(line)
        except KdnaNativeError as exc:
            exc.detail["line"] = line[:500]
            raise
        projected = project_read(payload, 0, "")
        projected["versions"] = self.versions
        return projected

    def close(self) -> dict[str, Any]:
        try:
            if self.proc.stdin is not None and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        stderr = ""
        if self.proc.stderr is not None:
            try:
                stderr = self.proc.stderr.read()
            except OSError:
                stderr = ""
        return {
            "exit_code": self.proc.returncode,
            "stderr": stderr[:MAX_STDERR_BYTES],
            "stderr_truncated": len(stderr) > MAX_STDERR_BYTES,
        }

    def abort(self) -> None:
        try:
            if self.proc.stdin is not None and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.kill()
            self.proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass


_CONTRACT_TUPLE_LOCK = threading.Lock()
_CONTRACT_TUPLE_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _resolve_contract_tuple(binding: dict[str, Any], *, timeout: int = 30) -> Optional[dict[str, Any]]:
    """Fetch and cache the CLI's current contract tuple once per (node, cli_js)."""
    cache_key = (str(binding.get("node") or ""), str(binding.get("js") or ""))
    with _CONTRACT_TUPLE_LOCK:
        cached = _CONTRACT_TUPLE_CACHE.get(cache_key)
        if cached is not None:
            return dict(cached)
    run = _run(["doctor", "--json"], binding=binding, timeout=timeout)
    if run.get("ok") is not True or run.get("exit_code") != 0:
        return None
    try:
        payload = _parse_json(run["stdout"])
    except KdnaNativeError:
        return None
    contract = payload.get("contract") if isinstance(payload, dict) else None
    tuple_value = contract.get("tuple") if isinstance(contract, dict) else None
    if not isinstance(tuple_value, dict):
        return None
    with _CONTRACT_TUPLE_LOCK:
        _CONTRACT_TUPLE_CACHE[cache_key] = dict(tuple_value)
    return dict(tuple_value)


class _PooledSessionEntry:
    def __init__(self, key: tuple[Any, ...], proc: _SessionProcess, tuple_value: dict[str, Any]) -> None:
        self.key = key
        self.proc = proc
        self.tuple_value = tuple_value
        self.lock = threading.Lock()
        self.last_used = time.monotonic()


class _ReadSessionPool:
    """Thread-safe pool of warm ``kdna read --session`` processes.

    Eliminates repeated Node.js cold starts across routing, overview, exact
    selection, and target expansion within a turn or across consecutive turns.
    Entries automatically invalidate when any underlying ``.kdna`` file's mtime
    or size changes on disk, and expire after ``idle_ttl_s``.
    """

    def __init__(self, *, max_sessions: int = 8, idle_ttl_s: float = 120.0) -> None:
        self._max_sessions = max_sessions
        self._idle_ttl_s = idle_ttl_s
        self._pool_lock = threading.Lock()
        self._entries: dict[tuple[Any, ...], _PooledSessionEntry] = {}

    @staticmethod
    def _file_fingerprint(abs_path: str) -> tuple[str, int, int]:
        st = os.stat(abs_path)
        return (abs_path, int(st.st_mtime_ns), int(st.st_size))

    @staticmethod
    def _passphrase_tag(passphrase: Optional[str]) -> str:
        if not passphrase:
            return ""
        return hashlib.sha256(passphrase.encode("utf-8")).hexdigest()

    def _evict_expired_locked(self, now_ts: float) -> list[_PooledSessionEntry]:
        stale: list[_PooledSessionEntry] = []
        for key, entry in list(self._entries.items()):
            if (not entry.proc.is_alive()) or (now_ts - entry.last_used > self._idle_ttl_s):
                stale.append(self._entries.pop(key))
        while len(self._entries) >= self._max_sessions:
            oldest_key = min(self._entries, key=lambda k: self._entries[k].last_used)
            stale.append(self._entries.pop(oldest_key))
        return stale

    def _spawn(
        self,
        *,
        abs_assets: list[str],
        view: str,
        budget_strategy: str,
        passphrase: Optional[str],
        binding: dict[str, Any],
        timeout: int,
        max_json_bytes: int,
    ) -> _PooledSessionEntry:
        tuple_value = _resolve_contract_tuple(binding)
        if not isinstance(tuple_value, dict):
            raise KdnaNativeError("KDNA_SESSION_TUPLE_MISSING", "Unable to resolve contract tuple from CLI doctor")
        with _PasswordTransport() as pw:
            pw.add(passphrase=passphrase)
            if len(abs_assets) == 1:
                argv = ["read", abs_assets[0], "--session", "--allow-read", "--view", view, "--format", "json"]
            else:
                argv = [
                    "read",
                    "--assets",
                    ",".join(abs_assets),
                    "--session",
                    "--allow-read",
                    "--view",
                    view,
                    "--format",
                    "json",
                ]
            if budget_strategy and (budget_strategy != "degrade" or view == "body"):
                argv += ["--budget-strategy", budget_strategy]
            argv.extend(pw.flags)
            proc = _SessionProcess(
                argv,
                timeout,
                max_json_bytes,
                binding=binding,
                extra_env=pw.extra_env or None,
                pass_fds=pw.pass_fds,
            )
        return _PooledSessionEntry((), proc, tuple_value)

    def execute(
        self,
        abs_assets: list[str],
        request_builder,
        *,
        view: str = "body",
        budget_strategy: str = "degrade",
        passphrase: Optional[str] = None,
        timeout: int = DEFAULT_TIMEOUT,
        max_json_bytes: int = MAX_JSON_BYTES,
    ) -> dict[str, Any]:
        try:
            binding = resolve_cli()
            fingerprints = tuple(self._file_fingerprint(path) for path in abs_assets)
        except KdnaNativeError as exc:
            return exc.as_dict()
        except OSError as exc:
            return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}

        key = (
            binding["node"],
            binding["js"],
            fingerprints,
            view,
            budget_strategy,
            self._passphrase_tag(passphrase),
        )
        for attempt in range(2):
            evicted: list[_PooledSessionEntry] = []
            with self._pool_lock:
                entry = self._entries.get(key)
                if entry is not None and not entry.proc.is_alive():
                    evicted.append(self._entries.pop(key))
                    entry = None
                if entry is None:
                    evicted.extend(self._evict_expired_locked(time.monotonic()))
            for dead in evicted:
                dead.proc.abort()

            if entry is None:
                try:
                    new_entry = self._spawn(
                        abs_assets=abs_assets,
                        view=view,
                        budget_strategy=budget_strategy,
                        passphrase=passphrase,
                        binding=binding,
                        timeout=timeout,
                        max_json_bytes=max_json_bytes,
                    )
                except KdnaNativeError as exc:
                    return exc.as_dict()
                new_entry.key = key
                with self._pool_lock:
                    existing = self._entries.get(key)
                    if existing is not None and existing.proc.is_alive():
                        new_entry.proc.abort()
                        entry = existing
                    else:
                        self._entries[key] = new_entry
                        entry = new_entry

            with entry.lock:
                entry.last_used = time.monotonic()
                try:
                    req = request_builder(entry.tuple_value)
                    entry.proc.send(req)
                    result = entry.proc.receive(reset_byte_counter=True)
                    entry.last_used = time.monotonic()
                    return result
                except KdnaNativeError as exc:
                    with self._pool_lock:
                        if self._entries.get(key) is entry:
                            self._entries.pop(key, None)
                    entry.proc.abort()
                    if attempt == 0 and exc.code == "KDNA_CLI_SESSION_CLOSED":
                        continue
                    return exc.as_dict()
        return {"ok": False, "error": "KDNA_CLI_SESSION_CLOSED", "message": "persistent session failed"}

    def close_all(self) -> None:
        with self._pool_lock:
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            entry.proc.abort()


_READ_SESSION_POOL = _ReadSessionPool()
atexit.register(_READ_SESSION_POOL.close_all)


def close_read_sessions() -> None:
    """Terminate all pooled persistent ``kdna read --session`` worker processes."""
    _READ_SESSION_POOL.close_all()


def _normalize_session_assets(
    assets: str | list[str],
    workspace: Optional[str],
) -> list[str]:
    items = [assets] if isinstance(assets, str) else list(assets or [])
    if not items:
        raise KdnaNativeError("KDNA_READ_ASSETS_INVALID", "at least one .kdna asset path is required")
    resolved: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item.strip() or "," in item:
            raise KdnaNativeError("KDNA_PATH_INVALID", "each asset path must be a non-empty string without ','")
        try:
            resolved.append(_abs(workspace, item))
        except (ValueError, OSError) as exc:
            raise KdnaNativeError("KDNA_PATH_INVALID", str(exc)) from exc
    return resolved


def session_read_overview(
    assets: str | list[str],
    *,
    budget: int = 32_000,
    budget_strategy: str = "degrade",
    asset_id: Optional[str] = None,
    asset_version: Optional[str] = None,
    artifact_digest: Optional[str] = None,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Read an asset (or multi-asset) overview over a warm persistent CLI ``--session``."""
    try:
        abs_assets = _normalize_session_assets(assets, workspace)
    except KdnaNativeError as exc:
        return exc.as_dict()

    def _build(tuple_value: dict[str, Any]) -> dict[str, Any]:
        req: dict[str, Any] = {
            "request_id": f"work:{uuid.uuid4()}",
            "tuple": tuple_value,
            "mode": "overview",
            "budget_bytes": budget,
            "budget_strategy": budget_strategy,
            "selection": None,
            "handle": None,
        }
        if asset_id:
            req["asset_id"] = asset_id
        if asset_version:
            req["asset_version"] = asset_version
        if artifact_digest:
            req["artifact_digest"] = artifact_digest
        return req

    return _READ_SESSION_POOL.execute(
        abs_assets,
        _build,
        view="body",
        budget_strategy=budget_strategy,
        passphrase=passphrase,
        timeout=timeout,
    )


def session_read_catalog(
    assets: str | list[str],
    *,
    budget: int = 1_000_000,
    view: str = "body",
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Read an asset (or multi-asset) catalog over a warm persistent CLI ``--session``."""
    try:
        abs_assets = _normalize_session_assets(assets, workspace)
    except KdnaNativeError as exc:
        return exc.as_dict()

    def _build(tuple_value: dict[str, Any]) -> dict[str, Any]:
        return _request(
            tuple_value=tuple_value,
            budget=budget,
            mode="catalog",
            selection=None,
            handle=None,
        )

    return _READ_SESSION_POOL.execute(
        abs_assets,
        _build,
        view=view,
        budget_strategy="degrade" if view == "body" else "strict",
        passphrase=passphrase,
        timeout=timeout,
    )


def session_read_exact(
    assets: str | list[str],
    selection: dict[str, Any],
    *,
    budget: int = 64_000,
    view: str = "body",
    compact: bool = True,
    budget_strategy: str = "degrade",
    artifact_digest: Optional[str] = None,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Read an exact judgment closure over a warm persistent CLI ``--session``."""
    try:
        abs_assets = _normalize_session_assets(assets, workspace)
        _selection_args(selection)
    except KdnaNativeError as exc:
        return exc.as_dict()

    def _build(tuple_value: dict[str, Any]) -> dict[str, Any]:
        req = _request(
            tuple_value=tuple_value,
            budget=budget,
            mode="exact_selection",
            selection=dict(selection),
            handle=None,
        )
        req["compact"] = compact
        req["budget_strategy"] = budget_strategy
        if artifact_digest:
            req["artifact_digest"] = artifact_digest
        return req

    return _READ_SESSION_POOL.execute(
        abs_assets,
        _build,
        view=view,
        budget_strategy=budget_strategy,
        passphrase=passphrase,
        timeout=timeout,
    )


def session_expand_target(
    assets: str | list[str],
    target: str,
    *,
    budget: int = 32_000,
    budget_strategy: str = "degrade",
    asset_id: Optional[str] = None,
    asset_version: Optional[str] = None,
    artifact_digest: Optional[str] = None,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Expand a specific target (``<kind>:<id>``) over a warm persistent CLI ``--session``."""
    try:
        abs_assets = _normalize_session_assets(assets, workspace)
    except KdnaNativeError as exc:
        return exc.as_dict()
    if not isinstance(target, str) or not target.strip() or ":" not in target:
        return {
            "ok": False,
            "error": "KDNA_READ_EXPAND_TARGET_INVALID",
            "message": "target must be a non-empty '<kind>:<id>' string",
        }

    def _build(tuple_value: dict[str, Any]) -> dict[str, Any]:
        req: dict[str, Any] = {
            "request_id": f"work:{uuid.uuid4()}",
            "tuple": tuple_value,
            "mode": "expand",
            "budget_bytes": budget,
            "budget_strategy": budget_strategy,
            "compact": True,
            "expand_target": target.strip(),
            "selection": None,
            "handle": None,
        }
        if asset_id:
            req["asset_id"] = asset_id
        if asset_version:
            req["asset_version"] = asset_version
        if artifact_digest:
            req["artifact_digest"] = artifact_digest
        return req

    return _READ_SESSION_POOL.execute(
        abs_assets,
        _build,
        view="body",
        budget_strategy=budget_strategy,
        passphrase=passphrase,
        timeout=timeout,
    )


def session_expand(
    asset: str,
    selection: dict[str, Any],
    budget: int = 1_000_000,
    *,
    view: str = "raw",
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
    max_json_bytes: Optional[int] = None,
) -> dict[str, Any]:
    """exact_selection followed by expand, reusing the returned handle verbatim."""
    limit = MAX_JSON_BYTES if max_json_bytes is None else max_json_bytes
    if view not in READ_VIEWS:
        return {"ok": False, "error": "KDNA_READ_VIEW_INVALID", "view": view}
    if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
        return {"ok": False, "error": "KDNA_READ_BUDGET_INVALID", "budget": budget}
    try:
        _selection_args(selection)
    except KdnaNativeError as exc:
        return exc.as_dict()

    # The CLI's own tuple comes from the file; the session request must carry it.
    catalog = read(
        asset,
        "catalog",
        budget,
        view="raw",
        workspace=workspace,
        timeout=timeout,
        max_json_bytes=limit,
    )
    if catalog.get("ok") is not True:
        return {"ok": False, "error": "KDNA_SESSION_CATALOG_FAILED", "catalog": catalog}
    tuple_value = catalog.get("tuple")
    if not isinstance(tuple_value, dict):
        return {"ok": False, "error": "KDNA_SESSION_TUPLE_MISSING", "catalog": catalog}

    try:
        abs_asset = _abs(workspace, asset)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    argv = [
        "read",
        abs_asset,
        "--session",
        "--allow-read",
        "--view",
        view,
    ]
    session = _SessionProcess(argv, timeout, limit)
    try:
        exact_request = _request(
            tuple_value=tuple_value,
            budget=budget,
            mode="exact_selection",
            selection=selection,
            handle=None,
        )
        session.send(exact_request)
        exact = session.receive()
        handles = exact.get("expansion_handles") or []
        if exact.get("ok") is not True or not handles:
            return {
                "ok": False,
                "error": "KDNA_SESSION_HANDLE_MISSING",
                "exact": exact,
                "session": session.close(),
            }

        expand_request = _request(
            tuple_value=tuple_value,
            budget=budget,
            mode="expand",
            selection=selection,
            handle=handles[0],
        )
        session.send(expand_request)
        expanded = session.receive()
        closed = session.close()
        return {
            "ok": expanded.get("ok") is True,
            "tuple": tuple_value,
            "exact": exact,
            "expand": expanded,
            "session": closed,
            "selection": selection,
            "budget_bytes": budget,
        }
    except KdnaNativeError as exc:
        session.abort()
        exc.detail["selection"] = selection
        return exc.as_dict()
    finally:
        if session.proc.poll() is None:
            session.abort()


# --------------------------------------------------------------------------- #
# Create / source contract
# --------------------------------------------------------------------------- #

def _command_result(
    run: dict[str, Any],
    *,
    success_statuses: tuple[str, ...],
) -> dict[str, Any]:
    if run.get("ok") is not True:
        return run
    try:
        payload = _parse_json(run["stdout"])
    except KdnaNativeError as exc:
        exc.detail.update({"exit_code": run["exit_code"], "stderr": run["stderr"]})
        return exc.as_dict()
    status = payload.get("status") if isinstance(payload, dict) else None
    return {
        "ok": run["exit_code"] == 0 and status in success_statuses,
        "exit_code": run["exit_code"],
        "status": status,
        "result": payload,
        "stderr": run["stderr"],
        "stderr_truncated": run["stderr_truncated"],
    }


_CREATE_COMPRESSIONS = ("none", "rfc0024-tier0", "rfc0024-tier1")


def create(
    authored_json: str,
    output: str,
    *,
    draft: bool = False,
    checksums: bool = True,
    compression: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Wrap ``kdna create`` (authored JSON or ``--draft`` for ``kdna.draft/1``).

    The CLI enforces no-replace; the adapter never rewrites output.
    """
    if compression is not None and compression not in _CREATE_COMPRESSIONS:
        return {
            "ok": False,
            "error": "KDNA_COMPRESSION_INVALID",
            "message": f"compression must be one of {_CREATE_COMPRESSIONS}, got {compression!r}",
        }
    try:
        abs_in = _abs(workspace, authored_json)
        abs_out = _abs(workspace, output)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    argv = ["create"]
    if draft:
        argv.append("--draft")
    argv += [abs_in, "--output", abs_out, "--allow-create"]
    if compression is not None:
        argv += ["--compression", compression]
    if not checksums:
        argv.append("--no-checksums")
    private_out = _is_private_dir(abs_out)
    run = _run(argv, umask=0o077 if private_out else None, timeout=timeout)
    result = _command_result(run, success_statuses=("saved",))
    if private_out and result.get("ok"):
        _enforce_private_file_mode(abs_out)
    return result


def compile_draft(
    draft_json: str,
    *,
    output: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Wrap ``kdna compile <draft.json>`` for ``kdna.draft/1`` -> ``{manifest,payload,members}``."""
    try:
        abs_in = _abs(workspace, draft_json)
        abs_out = _abs(workspace, output) if output is not None else None
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    argv = ["compile", abs_in, "--format", "json"]
    if abs_out is not None:
        argv += ["--output", abs_out]
    run = _run(argv, timeout=timeout)
    if run.get("ok") is not True:
        return run
    try:
        payload = _parse_json(run["stdout"])
    except KdnaNativeError as exc:
        exc.detail.update({"exit_code": run["exit_code"], "stderr": run["stderr"]})
        return exc.as_dict()
    if abs_out is not None:
        status = payload.get("status") if isinstance(payload, dict) else None
        return {
            "ok": run["exit_code"] == 0 and status == "saved",
            "exit_code": run["exit_code"],
            "status": status,
            "result": payload,
            "stderr": run["stderr"],
            "stderr_truncated": run["stderr_truncated"],
            "versions": run.get("versions"),
        }
    is_authored = (
        isinstance(payload, dict)
        and isinstance(payload.get("manifest"), dict)
        and isinstance(payload.get("payload"), dict)
        and isinstance(payload.get("members"), list)
    )
    return {
        "ok": run["exit_code"] == 0 and is_authored,
        "exit_code": run["exit_code"],
        "status": "compiled" if is_authored else (payload.get("status") if isinstance(payload, dict) else None),
        "authored": payload if is_authored else None,
        "result": payload,
        "stderr": run["stderr"],
        "stderr_truncated": run["stderr_truncated"],
        "versions": run.get("versions"),
    }


def validate_input(
    input_json: str,
    *,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Wrap ``kdna validate-input <file.json> --format json``."""
    try:
        abs_in = _abs(workspace, input_json)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    run = _run(["validate-input", abs_in, "--format", "json"], timeout=timeout)
    return _command_result(run, success_statuses=("valid",))


def diff(
    left: str,
    right: str,
    *,
    verbose: bool = False,
    passphrase: Optional[str] = None,
    left_passphrase: Optional[str] = None,
    right_passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Wrap ``kdna diff <left.kdna> <right.kdna> --format json``."""
    try:
        abs_left = _abs(workspace, left)
        abs_right = _abs(workspace, right)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    with _PasswordTransport() as pw:
        try:
            for prefix, env_name, secret in (
                ("--password", "KDNA_NATIVE_PASSPHRASE", passphrase),
                ("--left-password", "KDNA_NATIVE_LEFT_PASSPHRASE", left_passphrase),
                ("--right-password", "KDNA_NATIVE_RIGHT_PASSPHRASE", right_passphrase),
            ):
                pw.add(
                    flag_prefix=prefix,
                    env_var_default=env_name,
                    passphrase=secret,
                    workspace=workspace,
                )
        except KdnaNativeError as exc:
            return exc.as_dict()
        argv = ["diff", abs_left, abs_right, "--format", "json"]
        if verbose:
            argv.append("--verbose")
        argv.extend(pw.flags)
        run = _run(argv, extra_env=pw.extra_env or None, pass_fds=pw.pass_fds, timeout=timeout)
    if run.get("ok") is not True:
        return run
    try:
        payload = _parse_json(run["stdout"])
    except KdnaNativeError as exc:
        exc.detail.update({"exit_code": run["exit_code"], "stderr": run["stderr"]})
        return exc.as_dict()
    is_diff = isinstance(payload, dict) and payload.get("format") == "kdna.diff/1"
    return {
        "ok": run["exit_code"] == 0 and is_diff,
        "kind": "diff",
        "exit_code": run["exit_code"],
        "status": "ok" if is_diff and run["exit_code"] == 0 else (payload.get("status") if isinstance(payload, dict) else None),
        "diff": payload if is_diff else None,
        "result": payload,
        "stderr": run["stderr"],
        "stderr_truncated": run["stderr_truncated"],
        "versions": run.get("versions"),
    }


def review(
    asset: str,
    *,
    format: str = "json",
    output: Optional[str] = None,
    allow_read: bool = True,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Wrap ``kdna review <asset.kdna> --allow-read`` for one-page review sheets."""
    if format not in ("json", "markdown", "human"):
        return {
            "ok": False,
            "error": "KDNA_REVIEW_FORMAT_INVALID",
            "message": "review format must be json, markdown, or human",
            "format": format,
        }
    try:
        abs_asset = _abs(workspace, asset)
        abs_out = _abs(workspace, output) if output is not None else None
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    with _PasswordTransport() as pw:
        try:
            pw.add(passphrase=passphrase, workspace=workspace)
        except KdnaNativeError as exc:
            return exc.as_dict()
        argv = ["review", abs_asset]
        if allow_read:
            argv.append("--allow-read")
        argv += ["--format", format]
        if abs_out is not None:
            argv += ["--output", abs_out]
        argv.extend(pw.flags)
        run = _run(argv, extra_env=pw.extra_env or None, pass_fds=pw.pass_fds, timeout=timeout)
    if run.get("ok") is not True:
        return run
    if abs_out is not None or format == "json":
        try:
            payload = _parse_json(run["stdout"])
        except KdnaNativeError as exc:
            exc.detail.update({"exit_code": run["exit_code"], "stderr": run["stderr"]})
            return exc.as_dict()
        if abs_out is not None:
            status = payload.get("status") if isinstance(payload, dict) else None
            return {
                "ok": run["exit_code"] == 0 and status == "saved",
                "kind": "review",
                "exit_code": run["exit_code"],
                "status": status,
                "result": payload,
                "stderr": run["stderr"],
                "stderr_truncated": run["stderr_truncated"],
                "versions": run.get("versions"),
            }
        is_review = isinstance(payload, dict) and payload.get("format") == "kdna.review/1"
        return {
            "ok": run["exit_code"] == 0 and is_review,
            "kind": "review",
            "exit_code": run["exit_code"],
            "status": "ok" if is_review and run["exit_code"] == 0 else (payload.get("status") if isinstance(payload, dict) else None),
            "review": payload if is_review else None,
            "result": payload,
            "stderr": run["stderr"],
            "stderr_truncated": run["stderr_truncated"],
            "versions": run.get("versions"),
        }
    return {
        "ok": run["exit_code"] == 0,
        "kind": "review",
        "format": format,
        "exit_code": run["exit_code"],
        "content": run["stdout"],
        "stderr": run["stderr"],
        "stderr_truncated": run["stderr_truncated"],
        "versions": run.get("versions"),
    }


def protect(
    asset: str,
    output: str,
    *,
    passphrase: Optional[str] = None,
    password_env: Optional[str] = None,
    password_file: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Wrap ``kdna protect`` for offline Container 0.6.0 AEAD password protection."""
    try:
        abs_asset = _abs(workspace, asset)
        abs_out = _abs(workspace, output)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    with _PasswordTransport() as pw:
        try:
            pw.add(
                passphrase=passphrase,
                password_env=password_env,
                password_file=password_file,
                workspace=workspace,
            )
        except KdnaNativeError as exc:
            return exc.as_dict()
        if not pw.flags:
            return {
                "ok": False,
                "error": "KDNA_PASSWORD_REQUIRED",
                "message": "protect requires passphrase, password_env, or password_file",
            }
        argv = ["protect", abs_asset, "--output", abs_out, "--format", "json", *pw.flags]
        run = _run(
            argv,
            extra_env=pw.extra_env or None,
            pass_fds=pw.pass_fds,
            umask=0o077,
            timeout=timeout,
        )
    result = _command_result(run, success_statuses=("saved",))
    if result.get("ok"):
        _enforce_private_file_mode(abs_out)
    return result


def unprotect(
    asset: str,
    output: str,
    *,
    passphrase: Optional[str] = None,
    password_env: Optional[str] = None,
    password_file: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Wrap ``kdna unprotect`` for offline decryption of a protected Container 0.6.0 asset."""
    try:
        abs_asset = _abs(workspace, asset)
        abs_out = _abs(workspace, output)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    with _PasswordTransport() as pw:
        try:
            pw.add(
                passphrase=passphrase,
                password_env=password_env,
                password_file=password_file,
                workspace=workspace,
            )
        except KdnaNativeError as exc:
            return exc.as_dict()
        if not pw.flags:
            return {
                "ok": False,
                "error": "KDNA_PASSWORD_REQUIRED",
                "message": "unprotect requires passphrase, password_env, or password_file",
            }
        argv = ["unprotect", abs_asset, "--output", abs_out, "--format", "json", *pw.flags]
        run = _run(
            argv,
            extra_env=pw.extra_env or None,
            pass_fds=pw.pass_fds,
            umask=0o077,
            timeout=timeout,
        )
    result = _command_result(run, success_statuses=("saved",))
    if result.get("ok"):
        _enforce_private_file_mode(abs_out)
    return result


def source_open(
    asset: str,
    expected_a: str,
    *,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Wrap ``kdna source-open``; ``expected_a`` is passed through unchanged."""
    try:
        abs_asset = _abs(workspace, asset)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    run = _run(
        [
            "source-open",
            abs_asset,
            "--expected-a",
            expected_a,
            "--allow-source",
        ],
        timeout=timeout,
    )
    return _command_result(run, success_statuses=("source_opened",))


def source_pack(
    asset: str,
    edits: str,
    expected_a: str,
    output: str,
    *,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Wrap ``kdna source-pack``; edits are a full replacement, output is a new file."""
    try:
        abs_asset = _abs(workspace, asset)
        abs_edits = _abs(workspace, edits)
        abs_out = _abs(workspace, output)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    private_out = _is_private_dir(abs_out)
    run = _run(
        [
            "source-pack",
            abs_asset,
            "--edits",
            abs_edits,
            "--expected-a",
            expected_a,
            "--output",
            abs_out,
            "--allow-source",
        ],
        umask=0o077 if private_out else None,
        timeout=timeout,
    )
    result = _command_result(run, success_statuses=("saved",))
    if private_out and result.get("ok"):
        _enforce_private_file_mode(abs_out)
    return result


# --------------------------------------------------------------------------- #
# Trace-first extraction & lint-core delegation (`@aikdna/kdna-cli@0.47.9+`)
# --------------------------------------------------------------------------- #

_EXTRACT_TRACE_FORMATS = ("json", "human", "kdna", "agents-md", "okf")

_TRACE_HELPER_ALLOWLIST: dict[str, frozenset[str]] = {
    "./lint-core.js": frozenset(
        {
            "runTraceCheck",
            "classifyStance",
            "detectExemplarProseContradiction",
            "normalizeJudgmentForTrace",
        }
    ),
    "./extract-trace.js": frozenset(
        {
            "extractGitDiffTraces",
            "parsePrReviewComments",
            "parseDocumentRedlines",
            "ingestPostmortemTraces",
            "ingestFeedbackTraces",
            "ingestExtraTraces",
            "buildTriagePacket",
            "applyHumanTriageDecisions",
        }
    ),
}

_TRACE_HELPER_RUNNER = """
const fs = require('node:fs');
const path = require('node:path');
const fromCLI = require('node:module').createRequire(path.resolve(process.argv[1]));
const req = JSON.parse(fs.readFileSync(0, 'utf8'));
let mod;
try {
  mod = fromCLI(req.module);
} catch (err) {
  process.stdout.write(JSON.stringify({
    ok: false,
    error: 'KDNA_CLI_TRACE_UNSUPPORTED',
    message: String((err && err.message) || err),
  }));
  process.exit(0);
}
const fn = mod && mod[req.fn];
if (typeof fn !== 'function') {
  process.stdout.write(JSON.stringify({
    ok: false,
    error: 'KDNA_CLI_TRACE_UNSUPPORTED',
    message: `${req.module} does not export ${req.fn}`,
  }));
  process.exit(0);
}
const value = fn(...(Array.isArray(req.args) ? req.args : []));
process.stdout.write(JSON.stringify({ ok: true, result: value === undefined ? null : value }));
"""


def extract_trace(
    *,
    request: Optional[dict[str, Any] | list[Any]] = None,
    git_repos: Optional[list[str]] = None,
    input_paths: Optional[list[str]] = None,
    pr_comments: Optional[list[str]] = None,
    redlines: Optional[list[str]] = None,
    asset_id: Optional[str] = None,
    title: Optional[str] = None,
    language: Optional[str] = None,
    max_judgments: Optional[int] = None,
    max_commits: Optional[int] = None,
    since: Optional[str] = None,
    author: Optional[str] = None,
    domain: Optional[str] = None,
    version: Optional[str] = None,
    summary: Optional[str] = None,
    now: Optional[str] = None,
    format: str = "json",
    output: Optional[str] = None,
    allow_create: bool = False,
    confirm_human: bool = False,
    allow_warnings: bool = False,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Run ``kdna extract-trace`` through the pinned native CLI (single source of truth)."""
    if format not in _EXTRACT_TRACE_FORMATS:
        return {
            "ok": False,
            "error": "KDNA_EXTRACT_TRACE_FORMAT_INVALID",
            "message": f"format must be one of {_EXTRACT_TRACE_FORMATS}, got {format!r}",
        }
    argv = ["extract-trace"]
    stdin_text: Optional[str] = None
    try:
        for repo in git_repos or []:
            argv += ["--git", _abs(workspace, repo)]
        for path in input_paths or []:
            argv += ["--input", "-" if path == "-" else _abs(workspace, path)]
        for path in pr_comments or []:
            argv += ["--pr-comments", "-" if path == "-" else _abs(workspace, path)]
        for path in redlines or []:
            argv += ["--redlines", "-" if path == "-" else _abs(workspace, path)]
        abs_out = _abs(workspace, output) if output is not None else None
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}

    if request is not None:
        argv += ["--input", "-"]
        stdin_text = json.dumps(request, ensure_ascii=False)

    for flag, val in (
        ("--asset-id", asset_id),
        ("--title", title),
        ("--language", language),
        ("--since", since),
        ("--author", author),
        ("--domain", domain),
        ("--version", version),
        ("--summary", summary),
        ("--now", now),
    ):
        if isinstance(val, str) and val.strip():
            argv += [flag, val.strip()]
    if isinstance(max_judgments, int) and not isinstance(max_judgments, bool) and max_judgments > 0:
        argv += ["--max-judgments", str(max_judgments)]
    if isinstance(max_commits, int) and not isinstance(max_commits, bool) and max_commits > 0:
        argv += ["--max-commits", str(max_commits)]

    argv += ["--format", format]
    if abs_out is not None:
        argv += ["--output", abs_out]
    if allow_create is True:
        argv.append("--allow-create")
    if confirm_human is True:
        argv.append("--confirm-human")
    if allow_warnings is True:
        argv.append("--allow-warnings")

    private_out = abs_out is not None and _is_private_dir(abs_out)
    run = _run(
        argv,
        stdin_text=stdin_text,
        umask=0o077 if private_out else None,
        timeout=timeout,
    )
    if run.get("ok") is not True:
        return run

    stdout = str(run.get("stdout") or "")
    stderr = str(run.get("stderr") or "")
    versions = run.get("versions")

    if format in ("json", "kdna"):
        try:
            payload = _parse_json(stdout)
        except KdnaNativeError as exc:
            combined = f"{stdout}\n{stderr}".lower()
            if any(tok in combined for tok in ("unknown command", "extract-trace", "unexpected command")):
                return {
                    "ok": False,
                    "error": "KDNA_CLI_TRACE_UNSUPPORTED",
                    "message": "Bound kdna CLI does not support `extract-trace` (requires >=0.47.9).",
                    "exit_code": run["exit_code"],
                    "stderr": stderr,
                    "versions": versions,
                }
            exc.detail.update({"exit_code": run["exit_code"], "stderr": stderr, "versions": versions})
            return exc.as_dict()
        if not isinstance(payload, dict):
            return {
                "ok": False,
                "error": "KDNA_CLI_OUTPUT_INVALID",
                "message": "kdna extract-trace returned non-object JSON",
                "exit_code": run["exit_code"],
                "stderr": stderr,
                "versions": versions,
            }
        ok = run["exit_code"] == 0 and payload.get("ok") is not False and payload.get("status") in ("extracted", "saved")
        if private_out and ok and abs_out is not None:
            _enforce_private_file_mode(abs_out)
        return {
            "ok": ok,
            "kind": "extract_trace",
            "format": format,
            "status": payload.get("status"),
            "exit_code": run["exit_code"],
            "result": payload,
            "stderr": stderr,
            "stderr_truncated": run["stderr_truncated"],
            "versions": versions,
        }

    # Text formats (`human`, `agents-md`, `okf`)
    if run["exit_code"] != 0:
        parsed_err: Optional[dict[str, Any]] = None
        try:
            maybe = _parse_json(stdout)
            if isinstance(maybe, dict):
                parsed_err = maybe
        except KdnaNativeError:
            parsed_err = None
        return {
            "ok": False,
            "kind": "extract_trace",
            "format": format,
            "exit_code": run["exit_code"],
            "result": parsed_err,
            "content": stdout,
            "stderr": stderr,
            "stderr_truncated": run["stderr_truncated"],
            "versions": versions,
        }
    return {
        "ok": True,
        "kind": "extract_trace",
        "format": format,
        "exit_code": run["exit_code"],
        "content": stdout,
        "stderr": stderr,
        "stderr_truncated": run["stderr_truncated"],
        "versions": versions,
    }


def invoke_cli_trace_helper(
    module_rel: str,
    fn_name: str,
    args: list[Any],
    *,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Invoke an allowlisted pure function from the bound CLI's ``lint-core.js`` or ``extract-trace.js``."""
    allowed_fns = _TRACE_HELPER_ALLOWLIST.get(module_rel)
    if allowed_fns is None or fn_name not in allowed_fns:
        return {
            "ok": False,
            "error": "KDNA_CLI_HELPER_NOT_ALLOWED",
            "message": f"Disallowed CLI helper target: {module_rel}:{fn_name}",
        }
    try:
        binding = resolve_cli()
    except KdnaNativeError as exc:
        return exc.as_dict()
    versions = binding_versions(binding)
    payload_in = json.dumps({"module": module_rel, "fn": fn_name, "args": args}, ensure_ascii=False)
    try:
        proc = subprocess.run(
            [binding["node"], "-e", _TRACE_HELPER_RUNNER, binding["js"]],
            input=payload_in,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            env=_cli_env(),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "KDNA_CLI_TIMEOUT", "message": f"CLI helper timed out after {timeout}s", "versions": versions}
    except (OSError, UnicodeError) as exc:
        return {"ok": False, "error": "KDNA_CLI_EXEC_FAILED", "message": str(exc), "versions": versions}

    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    if len(stdout.encode("utf-8")) > MAX_JSON_BYTES:
        return {"ok": False, "error": "KDNA_CLI_OUTPUT_LIMIT", "message": "CLI helper output exceeded byte limit", "versions": versions}
    if proc.returncode != 0:
        return {
            "ok": False,
            "error": "KDNA_CLI_HELPER_FAILED",
            "message": (stderr or stdout or f"exit {proc.returncode}")[:400],
            "exit_code": proc.returncode,
            "versions": versions,
        }
    try:
        decoded = _parse_json(stdout)
    except KdnaNativeError as exc:
        exc.detail.update({"exit_code": proc.returncode, "stderr": stderr[:400], "versions": versions})
        return exc.as_dict()
    if not isinstance(decoded, dict):
        return {"ok": False, "error": "KDNA_CLI_OUTPUT_INVALID", "message": "CLI helper returned non-object JSON", "versions": versions}
    if decoded.get("ok") is not True:
        return {
            "ok": False,
            "error": str(decoded.get("error") or "KDNA_CLI_TRACE_UNSUPPORTED"),
            "message": str(decoded.get("message") or "Bound CLI does not support native trace helper"),
            "versions": versions,
        }
    return {"ok": True, "result": decoded.get("result"), "versions": versions}
