"""KDNA CLI adapter for explicitly bound native toolchains.

The adapter binds one explicit JavaScript entry:

* ``COWORKER_KDNA_CLI_JS`` when set (authoritative; an invalid value never falls
  back to the app-private default), otherwise
* the bundled/app-private ``kdna-native`` tree (``_MEIPASS`` when frozen,
  ``~/.kdnawork/kdna-native`` otherwise).

The companion manifests must match a verified CLI/Core/Read version tuple.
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

import json
import os
import queue
import shutil
import stat
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

CLI_PACKAGE = "@aikdna/kdna-cli"
CORE_PACKAGE = "@aikdna/kdna-core"
READ_PACKAGE = "@aikdna/kdna-read"
CLI_VERSION = "0.47.4"
CORE_VERSION = "0.37.14"
READ_VERSION = "0.13.8"

# The third value is the limit for one-shot exact reads. The pinned CLI sends
# a catalog-ordered selection through Read; its disclosure budget still applies.
_PINNED_CLI_COMPANIONS = (CORE_VERSION, READ_VERSION, None)
# Older installations remain usable only through an explicit source binding.
_EXPLICIT_CLI_COMPANIONS = {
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
DEFAULT_TIMEOUT = 120

READ_CHANNELS = (
    "read_envelope",
    "admission_rejection",
    "no_body_control",
    "transport_failure",
)
READ_MODES = ("catalog", "whole_asset", "exact_selection")
READ_VIEWS = ("raw", "full", "body")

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
    companions = None
    if cli_version == CLI_VERSION:
        companions = _PINNED_CLI_COMPANIONS
    elif source == "env" and isinstance(cli_version, str):
        companions = _EXPLICIT_CLI_COMPANIONS.get(cli_version)
    if companions is None:
        raise KdnaNativeError(
            "KDNA_CLI_VERSION_MISMATCH",
            f"{CLI_PACKAGE} must match a pinned version (found {cli_version!r})",
            {"package": CLI_PACKAGE, "expected": CLI_VERSION, "found": cli_version, "path": str(cli_path)},
        )
    _check_version(cli_manifest, CLI_PACKAGE, cli_version, cli_path)
    expected_core, expected_read, max_judgment_ids = companions

    core_path, core_manifest = _find_package(cli_dir, CORE_PACKAGE, CORE_PACKAGE)
    core_version = _check_version(core_manifest, CORE_PACKAGE, expected_core, core_path)

    read_path, read_manifest = _find_package(cli_dir, READ_PACKAGE, READ_PACKAGE)
    read_version = _check_version(read_manifest, READ_PACKAGE, expected_read, read_path)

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
        pw_flags, pw_env = _password_flags(passphrase=passphrase, workspace=workspace)
    except KdnaNativeError as exc:
        return exc.as_dict()
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    argv = ["inspect", abs_asset]
    if metadata:
        argv.append("--metadata")
    argv.append("--json")
    argv.extend(pw_flags)
    run = _run(
        argv,
        extra_env=pw_env or None,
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
    out: dict[str, Any] = {
        "ok": status in accepted_statuses and run["exit_code"] == 0,
        "kind": "inspect",
        "status": status,
        "tuple": payload.get("tuple"),
        "asset": payload.get("asset"),
        "digests": payload.get("digests"),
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
        pw_flags, pw_env = _password_flags(passphrase=passphrase, workspace=workspace)
    except KdnaNativeError as exc:
        return exc.as_dict()
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    argv = ["validate", abs_asset, "--json"]
    if system:
        argv.append("--system")
    argv.extend(pw_flags)
    run = _run(argv, extra_env=pw_env or None, timeout=timeout)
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
        compact_contract = payload.get("compact")
        multi_asset_contract = payload.get("multi_asset")
        view_contract = payload.get("view_contract")
        view_name = payload.get("view")
        if isinstance(compact_contract, str) and compact_contract:
            ok = status in ("ready", "catalog_only") and exit_code == 0
            result.update(
                {
                    "ok": ok,
                    "kind": "compact_view",
                    "compact": compact_contract,
                    "view_contract": view_contract,
                    "view": view_name,
                    "status": status,
                    "asset": payload.get("asset"),
                    "snapshot_id": payload.get("snapshot_id"),
                    "attested": payload.get("attested"),
                    "judgments": payload.get("judgments"),
                    "declarations": payload.get("declarations"),
                    "deferred_summary": payload.get("deferred_summary"),
                    "payload": payload,
                }
            )
            if exit_code != 0:
                result["error"] = "KDNA_READ_EXIT_CHANNEL_MISMATCH"
            return result
        if isinstance(multi_asset_contract, str) and multi_asset_contract:
            ok = status in ("ready", "catalog_only") and exit_code == 0
            result.update(
                {
                    "ok": ok,
                    "kind": "multi_catalog",
                    "multi_asset": multi_asset_contract,
                    "status": status,
                    "asset_count": payload.get("asset_count"),
                    "assets": payload.get("assets"),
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
                    "snapshot_id": fingerprint.get("snapshot_id"),
                    "attested": fingerprint.get("attested"),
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
        result.update(
            {
                "ok": ok,
                "kind": "read_envelope",
                "status": status,
                "contract": envelope.get("contract"),
                "tuple": envelope.get("tuple"),
                "asset": envelope.get("asset"),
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
    assets: Optional[list[str]] = None,
    view: str = "raw",
    compact: bool = False,
    allow_read: bool = True,
    passphrase: Optional[str] = None,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
    max_json_bytes: Optional[int] = None,
) -> dict[str, Any]:
    """Run one Read call against the pinned native CLI and preserve its channel semantics.

    ``allow_read=True`` (default) passes ``--allow-read`` for explicit authorized reads.
    ``allow_read=False`` omits ``--allow-read`` for non-disclosing read-gate checks.
    Supports ``--view body``, ``--compact`` (requires ``view="body"``), ``--section``,
    and multi-asset ``--assets`` via ``assets=[...]`` or ``read_assets(...)``.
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
            compact=compact,
            allow_read=allow_read,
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
    if compact and view != "body":
        return {
            "ok": False,
            "error": "KDNA_READ_COMPACT_REQUIRES_BODY_VIEW",
            "message": "--compact is only valid with view='body'",
            "view": view,
        }
    if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
        return {"ok": False, "error": "KDNA_READ_BUDGET_INVALID", "budget": budget}
    binding = None
    try:
        section_args = _section_args(section)
    except KdnaNativeError as exc:
        return exc.as_dict()
    if mode == "exact_selection":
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

    try:
        abs_asset = _abs(workspace, asset)
        pw_flags, pw_env = _password_flags(passphrase=passphrase, workspace=workspace)
    except KdnaNativeError as exc:
        return exc.as_dict()
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    argv = [
        "read",
        abs_asset,
        "--mode",
        mode,
        "--budget",
        str(budget),
    ]
    if allow_read:
        argv.append("--allow-read")
    argv += ["--view", view]
    if compact:
        argv.append("--compact")
    argv += [*section_args, *selection_args, *pw_flags]
    run = _run(
        argv,
        binding=binding,
        extra_env=pw_env or None,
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


def read_assets(
    assets: list[str],
    *,
    mode: str = "catalog",
    compact: bool = False,
    allow_read: bool = True,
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
    if mode not in ("catalog",):
        return {
            "ok": False,
            "error": "KDNA_READ_MODE_INVALID",
            "message": "multi-asset read supports mode='catalog'",
            "mode": mode,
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
    argv = ["read", "--assets", ",".join(abs_assets), "--mode", mode, "--format", "json"]
    if allow_read:
        argv.append("--allow-read")
    if compact:
        argv.append("--compact")
    run = _run(
        argv,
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
        if binding["cli_version"] != CLI_VERSION:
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

    def __init__(self, argv: list[str], timeout: int, max_json_bytes: int) -> None:
        binding = resolve_cli()
        self.timeout = timeout
        self.max_json_bytes = max_json_bytes
        self.total_bytes = 0
        self.proc = subprocess.Popen(
            [binding["node"], binding["js"], *argv],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="strict",
            env=_cli_env(),
        )
        self._lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def send(self, request: dict[str, Any]) -> None:
        if self.proc.stdin is None:
            raise KdnaNativeError("KDNA_CLI_SESSION_CLOSED", "session stdin is closed")
        self.proc.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def receive(self) -> dict[str, Any]:
        try:
            line = self._lines.get(timeout=self.timeout)
        except queue.Empty as exc:
            raise KdnaNativeError(
                "KDNA_CLI_TIMEOUT", f"session did not answer within {self.timeout}s"
            ) from exc
        if line is None:
            raise KdnaNativeError("KDNA_CLI_SESSION_CLOSED", "session closed before a result")
        self.total_bytes += len(line.encode("utf-8"))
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
        return project_read(payload, 0, "")

    def close(self) -> dict[str, Any]:
        try:
            if self.proc.stdin is not None and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        stderr = ""
        if self.proc.stderr is not None:
            stderr = self.proc.stderr.read()
        return {
            "exit_code": self.proc.returncode,
            "stderr": stderr[:MAX_STDERR_BYTES],
            "stderr_truncated": len(stderr) > MAX_STDERR_BYTES,
        }

    def abort(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass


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


def create(
    authored_json: str,
    output: str,
    *,
    draft: bool = False,
    checksums: bool = True,
    workspace: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Wrap ``kdna create`` (authored JSON or ``--draft`` for ``kdna.draft/1``).

    The CLI enforces no-replace; the adapter never rewrites output.
    """
    try:
        abs_in = _abs(workspace, authored_json)
        abs_out = _abs(workspace, output)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    argv = ["create"]
    if draft:
        argv.append("--draft")
    argv += [abs_in, "--output", abs_out, "--allow-create"]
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
        pw_flags: list[str] = []
        pw_env: dict[str, str] = {}
        for prefix, env_name, secret in (
            ("--password", "KDNA_NATIVE_PASSPHRASE", passphrase),
            ("--left-password", "KDNA_NATIVE_LEFT_PASSPHRASE", left_passphrase),
            ("--right-password", "KDNA_NATIVE_RIGHT_PASSPHRASE", right_passphrase),
        ):
            flags, env = _password_flags(
                flag_prefix=prefix,
                env_var_default=env_name,
                passphrase=secret,
                workspace=workspace,
            )
            pw_flags.extend(flags)
            pw_env.update(env)
    except KdnaNativeError as exc:
        return exc.as_dict()
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    argv = ["diff", abs_left, abs_right, "--format", "json"]
    if verbose:
        argv.append("--verbose")
    argv.extend(pw_flags)
    run = _run(argv, extra_env=pw_env or None, timeout=timeout)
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
        pw_flags, pw_env = _password_flags(passphrase=passphrase, workspace=workspace)
    except KdnaNativeError as exc:
        return exc.as_dict()
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    argv = ["review", abs_asset]
    if allow_read:
        argv.append("--allow-read")
    argv += ["--format", format]
    if abs_out is not None:
        argv += ["--output", abs_out]
    argv.extend(pw_flags)
    run = _run(argv, extra_env=pw_env or None, timeout=timeout)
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
        pw_flags, pw_env = _password_flags(
            passphrase=passphrase,
            password_env=password_env,
            password_file=password_file,
            workspace=workspace,
        )
    except KdnaNativeError as exc:
        return exc.as_dict()
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    if not pw_flags:
        return {
            "ok": False,
            "error": "KDNA_PASSWORD_REQUIRED",
            "message": "protect requires passphrase, password_env, or password_file",
        }
    argv = ["protect", abs_asset, "--output", abs_out, "--format", "json", *pw_flags]
    run = _run(argv, extra_env=pw_env or None, umask=0o077, timeout=timeout)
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
        pw_flags, pw_env = _password_flags(
            passphrase=passphrase,
            password_env=password_env,
            password_file=password_file,
            workspace=workspace,
        )
    except KdnaNativeError as exc:
        return exc.as_dict()
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    if not pw_flags:
        return {
            "ok": False,
            "error": "KDNA_PASSWORD_REQUIRED",
            "message": "unprotect requires passphrase, password_env, or password_file",
        }
    argv = ["unprotect", abs_asset, "--output", abs_out, "--format", "json", *pw_flags]
    run = _run(argv, extra_env=pw_env or None, umask=0o077, timeout=timeout)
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
