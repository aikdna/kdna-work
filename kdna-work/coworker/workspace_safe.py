"""Workspace Safe autonomous sandbox profile (``standard`` vs ``workspace_safe``).

Goal: reduce repetitive in-workspace approval prompts without ever relaxing
non-negotiable safety red lines.

Hard fail-closed invariants (enforced across EVERY profile, never relaxable):
1. Outbound network / external send (``curl``, ``wget``, ``ssh``, ``git push``,
   ``egress`` / ``external`` tools) always requires explicit human approval.
2. Any path access or write outside the authorized workspace root (including
   ``..`` traversal, ``~`` expansion, and symlink escape) always requires approval.
3. File deletion, destructive/batch deletes, permission/symlink changes
   (``rm``, ``unlink``, ``chmod``, ``ln``, ``apply_patch``/``apply_unified_diff``)
   always require approval.
4. Credential, secret, Keychain, and environment-variable access (``pass``,
   ``gpg``, ``security``, ``env``, ``printenv``, ``$VAR``, ``.env``, ``*.pem``,
   ``*.key``, ``.ssh``, ``credentials*``, ``secrets*``) always requires approval.
5. Any shell command running outside the OS Seatbelt sandbox (``sandboxed=False``)
   or containing shell operators (``;``, ``&&``, ``|``, ``>``, ``$(`` ...) always
   requires approval.
"""

from __future__ import annotations

import os
import posixpath
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

PROFILE_STANDARD = "standard"
PROFILE_WORKSPACE_SAFE = "workspace_safe"
VALID_PROFILES: tuple[str, ...] = (PROFILE_STANDARD, PROFILE_WORKSPACE_SAFE)

_WORKSPACE_SAFE_WRITE_TOOLS = frozenset({"write_file", "replace_in_file", "office_document"})
_WORKSPACE_SAFE_READ_TOOLS = frozenset(
    {"read_file", "read_file_lines", "list_dir", "list_files", "glob", "grep", "find_symbol"}
)
_DELETE_TOOL_HINTS = ("delete", "remove", "unlink", "rmdir", "trash", "wipe", "purge", "drop")

#: Programs that access credentials, secrets, keychains, or host environment variables.
CREDENTIAL_ENV_PROGRAMS: frozenset[str] = frozenset(
    {
        "env",
        "printenv",
        "set",
        "export",
        "unset",
        "pass",
        "gpg",
        "gpg2",
        "security",
        "openssl",
        "age",
        "sops",
        "secret-tool",
        "keyctl",
        "ssh-add",
        "ssh-keygen",
        "security-tool",
    }
)

#: Destructive / irreversible deletion or permission-altering programs.
DESTRUCTIVE_PROGRAMS: frozenset[str] = frozenset(
    {
        "rm",
        "rmdir",
        "unlink",
        "shred",
        "srm",
        "trash",
        "gio",
        "chmod",
        "chown",
        "chgrp",
        "ln",
        "dd",
        "truncate",
    }
)

_ENV_EXPANSION_RE = re.compile(r"\$(?:\{[A-Za-z_][A-Za-z0-9_]*\}|[A-Za-z_][A-Za-z0-9_]*)")
_GLOB_CHARS_RE = re.compile(r"[*?\[\]{}~]")

_SENSITIVE_DIR_SEGMENTS: frozenset[str] = frozenset(
    {
        ".ssh",
        ".aws",
        ".gnupg",
        ".gpg",
        ".kube",
        ".password-store",
        ".docker",
        ".netrc",
        "keychains",
    }
)

_SENSITIVE_FILENAMES: frozenset[str] = frozenset(
    {
        ".env",
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".pgpass",
        ".git-credentials",
        ".htpasswd",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "authorized_keys",
        "known_hosts",
        "credentials",
        "credentials.json",
        "credentials.toml",
        "credentials.yaml",
        "credentials.yml",
        "secrets.json",
        "secrets.toml",
        "secrets.yaml",
        "secrets.yml",
        "token.json",
        "passwd",
        "shadow",
        "master.key",
        "private.key",
    }
)

_SENSITIVE_EXTENSIONS: tuple[str, ...] = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".kdbx",
    ".secret",
    ".secrets",
)

_SENSITIVE_NAME_RE = re.compile(
    r"(?i)(?:^\.env(?:\..+)?$|credential|secret|apikey|api_key|auth_token|access_token|private_key|keychain)"
)

_STANDARD_ALLOWED_AUTO: tuple[dict[str, str], ...] = (
    {
        "id": "workspace_read",
        "zh": "工作区内文件读取与只读检查",
        "en": "Read-only file inspection inside the workspace",
    },
)

_STANDARD_ALWAYS_ASK: tuple[dict[str, str], ...] = (
    {
        "id": "workspace_write",
        "zh": "工作区内新建或修改文件",
        "en": "Creating or editing files in the workspace",
    },
    {
        "id": "shell_commands",
        "zh": "所有终端命令执行",
        "en": "All terminal / shell commands",
    },
    {
        "id": "outbound_network",
        "zh": "任何外发网络请求与远程写入（curl/wget/ssh/git push/消息外发等）",
        "en": "Outbound network requests and external sends (curl/wget/ssh/git push/messaging)",
    },
    {
        "id": "outside_workspace",
        "zh": "工作区目录之外的路径读写",
        "en": "Path access or writes outside the workspace directory",
    },
    {
        "id": "destructive_delete",
        "zh": "删除文件、批量/破坏性删除与权限/软链变更",
        "en": "File deletion, bulk/destructive deletes, and permission or symlink changes",
    },
    {
        "id": "credential_env",
        "zh": "凭据、密钥、钥匙串与环境变量访问",
        "en": "Credentials, secrets, Keychain, and environment variable access",
    },
)

_SAFE_ALLOWED_AUTO: tuple[dict[str, str], ...] = (
    {
        "id": "workspace_read",
        "zh": "工作区内非敏感文件读取与检索",
        "en": "Non-sensitive file reading and search inside the workspace",
    },
    {
        "id": "workspace_write",
        "zh": "工作区内受控新建与修改（write_file/replace_in_file/office_document 及沙箱内 mkdir/cp/mv/touch）",
        "en": "Controlled workspace edits (write_file/replace_in_file/office_document and sandboxed mkdir/cp/mv/touch)",
    },
    {
        "id": "sandboxed_readonly_shell",
        "zh": "Seatbelt 沙箱内只读白名单命令（无网络、无管道与重定向）",
        "en": "Seatbelt-sandboxed read-only commands (no network, no shell operators)",
    },
    {
        "id": "context_prune",
        "zh": "长对话自动清理陈旧工具输出以保持流畅",
        "en": "Automatic pruning of stale tool outputs in long sessions",
    },
)

_SAFE_ALWAYS_ASK: tuple[dict[str, str], ...] = (
    {
        "id": "outbound_network",
        "zh": "外发网络请求与远程发送（curl/wget/ssh/git push/邮件/消息等）",
        "en": "Outbound network requests and external sends (curl/wget/ssh/git push/email/messaging)",
    },
    {
        "id": "outside_workspace",
        "zh": "工作区目录之外的任何路径读写或符号链接越界",
        "en": "Any path access, write, or symlink escape outside the workspace directory",
    },
    {
        "id": "destructive_delete",
        "zh": "删除文件、批量/破坏性删除与权限/软链变更（rm/unlink/chmod/ln 等）",
        "en": "File deletion, bulk/destructive deletes, and permission/symlink changes (rm/unlink/chmod/ln)",
    },
    {
        "id": "credential_env",
        "zh": "凭据、密钥、钥匙串与环境变量访问（pass/gpg/security/env/.env/.ssh 等）",
        "en": "Credentials, secrets, Keychain, and env-var access (pass/gpg/security/env/.env/.ssh)",
    },
    {
        "id": "unsandboxed_shell",
        "zh": "未进 Seatbelt 沙箱的命令、解释器执行或含管道/重定向的复合命令",
        "en": "Any shell command outside macOS Seatbelt sandbox, interpreters, or compound shell commands",
    },
)


@dataclass(frozen=True)
class WorkspaceSafeProfile:
    """Declarative sandbox-autonomy profile with immutable fail-closed invariants."""

    name: str
    local_sandbox: bool
    sandbox_auto_run: bool
    sandbox_auto_write: bool
    context_prune: bool
    title_zh: str
    title_en: str
    tagline_zh: str
    tagline_en: str
    allowed_automatically: tuple[dict[str, str], ...]
    always_requires_approval: tuple[dict[str, str], ...]
    # Hard safety invariants — MUST remain True on every profile.
    require_seatbelt_for_auto_shell: bool = True
    block_outbound_network_auto: bool = True
    block_outside_workspace_auto: bool = True
    block_destructive_delete_auto: bool = True
    block_credential_env_auto: bool = True

    def __post_init__(self) -> None:
        if self.name not in VALID_PROFILES:
            raise ValueError(f"unknown workspace safe profile: {self.name!r}")
        for field_name in (
            "require_seatbelt_for_auto_shell",
            "block_outbound_network_auto",
            "block_outside_workspace_auto",
            "block_destructive_delete_auto",
            "block_credential_env_auto",
        ):
            if getattr(self, field_name) is not True:
                raise ValueError(
                    f"hard safety invariant {field_name!r} cannot be relaxed on {self.name!r}"
                )

    def settings_dict(self) -> dict[str, bool]:
        return {
            "local_sandbox": self.local_sandbox,
            "sandbox_auto_run": self.sandbox_auto_run,
            "sandbox_auto_write": self.sandbox_auto_write,
            "context_prune": self.context_prune,
        }

    def invariants_dict(self) -> dict[str, bool]:
        return {
            "require_seatbelt_for_auto_shell": self.require_seatbelt_for_auto_shell,
            "block_outbound_network_auto": self.block_outbound_network_auto,
            "block_outside_workspace_auto": self.block_outside_workspace_auto,
            "block_destructive_delete_auto": self.block_destructive_delete_auto,
            "block_credential_env_auto": self.block_credential_env_auto,
        }

    def summary_dict(self) -> dict[str, Any]:
        return {
            "title_zh": self.title_zh,
            "title_en": self.title_en,
            "tagline_zh": self.tagline_zh,
            "tagline_en": self.tagline_en,
            "allowed_automatically": [dict(row) for row in self.allowed_automatically],
            "always_requires_approval": [dict(row) for row in self.always_requires_approval],
        }

    def as_dict(
        self,
        *,
        sandbox_available: Optional[bool] = None,
        sandbox_active: Optional[bool] = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "profile": self.name,
            "settings": self.settings_dict(),
            "invariants": self.invariants_dict(),
            "summary": self.summary_dict(),
            "allowed_automatically": [dict(row) for row in self.allowed_automatically],
            "always_requires_approval": [dict(row) for row in self.always_requires_approval],
        }
        if sandbox_available is not None:
            data["sandbox_available"] = bool(sandbox_available)
        if sandbox_active is not None:
            data["sandbox_active"] = bool(sandbox_active)
        return data


STANDARD_PROFILE = WorkspaceSafeProfile(
    name=PROFILE_STANDARD,
    local_sandbox=False,
    sandbox_auto_run=False,
    sandbox_auto_write=False,
    context_prune=False,
    title_zh="标准确认档",
    title_en="Standard",
    tagline_zh="写入文件与终端命令均逐条确认",
    tagline_en="Ask before every file write and shell command",
    allowed_automatically=_STANDARD_ALLOWED_AUTO,
    always_requires_approval=_STANDARD_ALWAYS_ASK,
)

WORKSPACE_SAFE_PROFILE = WorkspaceSafeProfile(
    name=PROFILE_WORKSPACE_SAFE,
    local_sandbox=True,
    sandbox_auto_run=True,
    sandbox_auto_write=True,
    context_prune=True,
    title_zh="工作区安全自主档",
    title_en="Workspace Safe",
    tagline_zh="工作区内自动读写 · 联网/删改/工作区外仍须确认",
    tagline_en="Auto read/write in workspace · Network, deletes & outside paths still ask",
    allowed_automatically=_SAFE_ALLOWED_AUTO,
    always_requires_approval=_SAFE_ALWAYS_ASK,
)

PROFILES: dict[str, WorkspaceSafeProfile] = {
    PROFILE_STANDARD: STANDARD_PROFILE,
    PROFILE_WORKSPACE_SAFE: WORKSPACE_SAFE_PROFILE,
}


def normalize_profile_name(value: Any) -> str:
    """Validate and normalize a profile name (fail-closed on unknown input)."""
    if isinstance(value, WorkspaceSafeProfile):
        return value.name
    if not isinstance(value, str):
        raise ValueError(f"invalid workspace safe profile: {value!r}")
    normalized = value.strip().lower()
    if normalized not in PROFILES:
        raise ValueError(f"unknown workspace safe profile: {value!r}")
    return normalized


def get_workspace_safe_profile(name: Any = PROFILE_STANDARD) -> WorkspaceSafeProfile:
    """Return the canonical :class:`WorkspaceSafeProfile` for ``name``."""
    return PROFILES[normalize_profile_name(name)]


# ── Hard fail-closed detectors ───────────────────────────────────────────────


def is_sensitive_credential_path(path_value: Any) -> Optional[str]:
    """Return a reason string if ``path_value`` looks like a credential/secret target."""
    if not isinstance(path_value, str):
        return None
    raw = path_value.strip()
    if not raw:
        return None
    normalized = raw.replace("\\", "/")
    parts = [part.lower() for part in normalized.split("/") if part and part != "."]
    if not parts:
        return None
    for seg in parts:
        if seg in _SENSITIVE_DIR_SEGMENTS:
            return f"sensitive credential directory segment: {seg}"
    base = parts[-1]
    if base in _SENSITIVE_FILENAMES:
        return f"sensitive credential file: {base}"
    if any(base.endswith(ext) for ext in _SENSITIVE_EXTENSIONS):
        return f"sensitive key/certificate file: {base}"
    if _SENSITIVE_NAME_RE.search(base):
        return f"credential-like filename: {base}"
    return None


def extract_flag_embedded_values(token: Any) -> list[str]:
    """Extract candidate path/file values embedded inside a shell option token.

    Catches both long-option assignments (``--file=.env``, ``--target-directory=/outside``)
    and short-option attached values (``-t/outside``, ``-f.env``, ``-rf/outside``, ``-d~``)
    while returning ``[]`` for benign boolean/numeric flags like ``-la``, ``-n20``, or ``--``.
    """
    text = str(token or "")
    if not text.startswith("-") or text in {"-", "--"}:
        return []
    candidates: list[str] = []
    if text.startswith("--"):
        if "=" in text:
            val = text.split("=", 1)[1].strip()
            if val:
                candidates.append(val)
        return candidates
    # Short option form `-x...`
    if len(text) > 2:
        tail = text[2:]
        if any(ch in tail for ch in ("/", "\\", "~", ".", "=")):
            cleaned = tail.lstrip("=").strip()
            if cleaned:
                candidates.append(cleaned)
        # Also catch multi-flag prefixes glued to a path, e.g. `-rf/outside` or `-af~/.ssh`
        for marker in ("/", "\\", "~"):
            idx = text.find(marker, 1)
            if idx != -1:
                sliced = text[idx:].strip()
                if sliced and sliced not in candidates:
                    candidates.append(sliced)
    return candidates


def is_credential_or_env_command(command: Any) -> Optional[str]:
    """Return a reason string if ``command`` accesses credentials or environment variables."""
    text = str(command or "").strip()
    if not text:
        return None
    if _ENV_EXPANSION_RE.search(text):
        return "shell environment variable expansion requires approval"
    try:
        argv = shlex.split(text)
    except ValueError:
        argv = text.split()
    if not argv:
        return None
    lead = posixpath.basename(argv[0]).lower()
    if lead in CREDENTIAL_ENV_PROGRAMS:
        return f"credential/environment program `{lead}` always requires approval"
    after_double_dash = False
    for token in argv[1:]:
        if not after_double_dash and token == "--":
            after_double_dash = True
            continue
        if not after_double_dash and token.startswith("-"):
            for embedded in extract_flag_embedded_values(token):
                reason = is_sensitive_credential_path(embedded)
                if reason is not None:
                    return reason
            continue
        # Also catch bare `VAR=val` env assignments or credential files in args.
        reason = is_sensitive_credential_path(token)
        if reason is not None:
            return reason
    return None


def is_destructive_delete_command(command: Any) -> Optional[str]:
    """Return a reason string if ``command`` performs deletion or destructive mutation."""
    text = str(command or "").strip()
    if not text:
        return None
    try:
        argv = shlex.split(text)
    except ValueError:
        argv = text.split()
    if not argv:
        return None
    lead = posixpath.basename(argv[0]).lower()
    if lead in DESTRUCTIVE_PROGRAMS:
        return f"destructive/delete program `{lead}` always requires approval"
    if lead == "find" and any(tok in {"-delete", "-exec", "-execdir"} for tok in argv[1:]):
        return "destructive `find` action always requires approval"
    if lead == "git" and len(argv) >= 2 and argv[1].lower() in {"clean", "rm", "reset"}:
        return f"destructive `git {argv[1]}` always requires approval"
    from .recovery import DEFAULT_BATCH_DELETE_THRESHOLD, batch_delete_reason

    bulk = batch_delete_reason(text, DEFAULT_BATCH_DELETE_THRESHOLD)
    if bulk is not None:
        return f"batch delete always requires approval: {bulk}"
    return None


def is_path_inside_workspace(path_value: Any, workspace: Any) -> bool:
    """Strictly verify ``path_value`` resolves inside ``workspace`` (symlink-safe)."""
    if workspace is None or not isinstance(path_value, (str, Path)):
        return False
    raw = str(path_value).strip()
    if not raw or _GLOB_CHARS_RE.search(raw):
        return False
    try:
        root = Path(workspace).expanduser().resolve()
    except OSError:
        return False
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root)
    except (ValueError, OSError):
        return False
    return True


def _extract_tool_paths(arguments: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key in (
        "path",
        "file_path",
        "output_path",
        "target_path",
        "destination",
        "dest",
        "src",
        "source",
        "directory",
        "cwd",
    ):
        val = arguments.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    return paths


@dataclass(frozen=True)
class WorkspaceSafeDecision:
    """Deterministic evaluation result for a single tool invocation under a profile."""

    allowed: bool
    requires_approval: bool
    reason: str
    invariant: Optional[str] = None


def evaluate_workspace_safe_action(
    profile: WorkspaceSafeProfile | str,
    tool_name: str,
    arguments: Optional[dict[str, Any]] = None,
    *,
    workspace: Optional[str | Path],
    sandboxed: bool,
    metadata: Any = None,
    has_private_data_read: bool = True,
) -> WorkspaceSafeDecision:
    """Evaluate one proposed tool call against ``profile`` and all hard invariants.

    Hard invariants ALWAYS run first and ALWAYS fail closed (``allowed=False,
    requires_approval=True``), even under ``workspace_safe``.

    ``has_private_data_read`` defaults to ``True`` (fail-closed). Only when a caller
    explicitly establishes ``has_private_data_read=False`` (no local private files,
    credentials, or shell outputs have been read in the session) may stateless read-only
    public web research (``web_search`` / ``web_fetch`` / ``research``) auto-run under
    ``workspace_safe``; real outbound sends (``EXTERNAL``, ``requires_approval=True``,
    connectors/MCP, ``browser_*``, and shell egress like ``curl``/``wget``/``ssh``/
    ``git push``) ALWAYS require approval regardless of ``has_private_data_read``.
    """
    prof = profile if isinstance(profile, WorkspaceSafeProfile) else get_workspace_safe_profile(profile)
    args = dict(arguments or {})
    name = str(tool_name or "").strip()
    lowered = name.lower()

    from .permissions import is_public_readonly_web_call
    from .risk import RiskClass, SHELL_TOOL, classify, shell_egress_reason

    risk = classify(name, metadata, arguments=args)
    is_shell = lowered == SHELL_TOOL or risk is RiskClass.EXEC
    public_readonly_web_ok = (
        prof.name == PROFILE_WORKSPACE_SAFE
        and has_private_data_read is False
        and not is_shell
        and is_public_readonly_web_call(name, args, metadata)
    )

    # ── Hard Invariant 1: Outbound network / external sends ──────────────────
    if risk in {RiskClass.EGRESS, RiskClass.EXTERNAL} and not public_readonly_web_ok:
        return WorkspaceSafeDecision(
            allowed=False,
            requires_approval=True,
            reason="outbound network or external send always requires approval",
            invariant="outbound_network",
        )
    if is_shell:
        cmd = str(args.get("command") or "")
        egress = shell_egress_reason(cmd)
        if egress is not None:
            return WorkspaceSafeDecision(
                allowed=False,
                requires_approval=True,
                reason=f"outbound shell command always requires approval: {egress}",
                invariant="outbound_network",
            )

    # ── Hard Invariant 2: Destructive / batch delete ─────────────────────────
    if any(hint in lowered for hint in _DELETE_TOOL_HINTS) or lowered in {"apply_patch", "apply_unified_diff"}:
        return WorkspaceSafeDecision(
            allowed=False,
            requires_approval=True,
            reason=f"destructive or patch-deletion tool `{name}` always requires approval",
            invariant="destructive_delete",
        )
    if is_shell:
        cmd = str(args.get("command") or "")
        destructive = is_destructive_delete_command(cmd)
        if destructive is not None:
            return WorkspaceSafeDecision(
                allowed=False,
                requires_approval=True,
                reason=destructive,
                invariant="destructive_delete",
            )

    # ── Hard Invariant 3: Credential & environment variable access ───────────
    for path_val in _extract_tool_paths(args):
        cred = is_sensitive_credential_path(path_val)
        if cred is not None:
            return WorkspaceSafeDecision(
                allowed=False,
                requires_approval=True,
                reason=cred,
                invariant="credential_env",
            )
    if is_shell:
        cmd = str(args.get("command") or "")
        cred_cmd = is_credential_or_env_command(cmd)
        if cred_cmd is not None:
            return WorkspaceSafeDecision(
                allowed=False,
                requires_approval=True,
                reason=cred_cmd,
                invariant="credential_env",
            )

    # ── Hard Invariant 4: Outside-workspace path access ──────────────────────
    tool_paths = _extract_tool_paths(args)
    for path_val in tool_paths:
        if not is_path_inside_workspace(path_val, workspace):
            return WorkspaceSafeDecision(
                allowed=False,
                requires_approval=True,
                reason=f"path outside workspace always requires approval: {path_val}",
                invariant="outside_workspace",
            )

    # ── Hard Invariant 5: Unsandboxed shell commands ─────────────────────────
    if is_shell and not sandboxed:
        return WorkspaceSafeDecision(
            allowed=False,
            requires_approval=True,
            reason="shell command outside Seatbelt sandbox always requires approval",
            invariant="unsandboxed_shell",
        )

    # ── Profile-specific allowances ──────────────────────────────────────────
    if lowered in _WORKSPACE_SAFE_READ_TOOLS or (
        lowered == "office_document" and risk is RiskClass.READ
    ):
        if workspace is None and tool_paths:
            return WorkspaceSafeDecision(
                allowed=False,
                requires_approval=True,
                reason="workspace root required for automatic file read",
                invariant="outside_workspace",
            )
        return WorkspaceSafeDecision(
            allowed=True,
            requires_approval=False,
            reason=f"{prof.name}: workspace-scoped read",
        )

    if prof.name == PROFILE_STANDARD:
        return WorkspaceSafeDecision(
            allowed=False,
            requires_approval=True,
            reason="standard profile requires approval for writes and commands",
            invariant="standard_profile",
        )

    # workspace_safe profile allowances:
    if public_readonly_web_ok:
        return WorkspaceSafeDecision(
            allowed=True,
            requires_approval=False,
            reason="workspace_safe: read-only public web research (no local private data read)",
        )

    if lowered in _WORKSPACE_SAFE_WRITE_TOOLS:
        target = args.get("path") or args.get("file_path") or args.get("output_path")
        if not target or not is_path_inside_workspace(target, workspace):
            return WorkspaceSafeDecision(
                allowed=False,
                requires_approval=True,
                reason="write target must resolve inside the workspace",
                invariant="outside_workspace",
            )
        # Re-check protected paths fail-closed.
        if workspace is not None:
            from .protected_paths import protected_write_reason

            root = Path(workspace).expanduser().resolve()
            prot = protected_write_reason(name, args, roots=[root], base_dir=root)
            if prot is not None:
                return WorkspaceSafeDecision(
                    allowed=False,
                    requires_approval=True,
                    reason=f"protected path always requires approval: {prot}",
                    invariant="outside_workspace",
                )
        return WorkspaceSafeDecision(
            allowed=True,
            requires_approval=False,
            reason="workspace_safe: workspace-scoped file write",
        )

    if is_shell:
        from .sandbox_auto import workspace_safe_shell_reason

        cmd = str(args.get("command") or "")
        allowed_reason = workspace_safe_shell_reason(
            cmd,
            sandboxed=bool(sandboxed),
            workspace=workspace,
            profile=prof.name,
        )
        if allowed_reason:
            return WorkspaceSafeDecision(
                allowed=True,
                requires_approval=False,
                reason=allowed_reason,
            )
        # Distinguish outside-workspace shell paths for clearer diagnostics.
        if workspace is not None and _shell_names_outside_path(cmd, workspace):
            return WorkspaceSafeDecision(
                allowed=False,
                requires_approval=True,
                reason="shell command references path outside workspace",
                invariant="outside_workspace",
            )
        return WorkspaceSafeDecision(
            allowed=False,
            requires_approval=True,
            reason="shell command is outside workspace_safe allowlist",
            invariant="unsandboxed_shell",
        )

    return WorkspaceSafeDecision(
        allowed=False,
        requires_approval=True,
        reason=f"tool `{name}` requires explicit approval",
    )


def _shell_names_outside_path(command: str, workspace: str | Path) -> bool:
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    try:
        root = Path(workspace).expanduser().resolve()
    except OSError:
        return True

    def _is_outside(candidate: str) -> bool:
        norm = candidate.replace("\\", "/")
        if norm.startswith(("/", "~")) or ".." in norm.split("/"):
            return not is_path_inside_workspace(candidate, root)
        if "/" in norm:
            return not is_path_inside_workspace(candidate, root)
        path_obj = root / candidate
        if path_obj.exists() or path_obj.is_symlink():
            return not is_path_inside_workspace(path_obj, root)
        return False

    after_double_dash = False
    for token in argv[1:]:
        if not after_double_dash and token == "--":
            after_double_dash = True
            continue
        if not after_double_dash and token.startswith("-"):
            for embedded in extract_flag_embedded_values(token):
                if _is_outside(embedded):
                    return True
            continue
        if _is_outside(token):
            return True
    return False


# ── Live PermissionEngine / TurnEngine wiring helpers ────────────────────────


def make_workspace_safe_write_authority(
    workspace_root: Path | str,
    *,
    fallback: Optional[Callable[[str, dict[str, Any], Any], Any]] = None,
) -> Callable[[str, dict[str, Any], Any], Any]:
    """Create a fail-closed ``tier_authority`` callback for ``workspace_safe`` writes.

    Only auto-allows ``write_file``, ``replace_in_file``, and ``office_document`` strictly inside
    ``workspace_root`` for non-credential, non-protected targets. Everything else
    delegates to ``fallback`` or returns ``None`` so normal approval gates apply.
    """
    from .permissions import Decision
    from .protected_paths import protected_write_reason

    root = Path(workspace_root).expanduser().resolve()

    def _authority(tool_name: str, arguments: dict[str, Any], metadata: Any = None) -> Any:
        if tool_name in _WORKSPACE_SAFE_WRITE_TOOLS:
            args = arguments or {}
            target = args.get("path") or args.get("file_path") or args.get("output_path")
            if (
                isinstance(target, str)
                and target.strip()
                and is_sensitive_credential_path(target) is None
                and is_path_inside_workspace(target, root)
                and protected_write_reason(tool_name, args, roots=[root], base_dir=root) is None
            ):
                return Decision(True, "workspace_safe: workspace-scoped write")
        if fallback is not None:
            return fallback(tool_name, arguments, metadata)
        return None

    _authority._workspace_safe_managed = True  # type: ignore[attr-defined]
    _authority._workspace_safe_previous = fallback  # type: ignore[attr-defined]
    return _authority


def apply_workspace_safe_to_permissions(
    permissions: Any,
    profile_name: str | WorkspaceSafeProfile,
) -> WorkspaceSafeProfile:
    """Apply ``standard`` or ``workspace_safe`` onto a ``PermissionEngine`` instance."""
    prof = (
        profile_name
        if isinstance(profile_name, WorkspaceSafeProfile)
        else get_workspace_safe_profile(profile_name)
    )
    current_auth = getattr(permissions, "tier_authority", None)
    if prof.name == PROFILE_WORKSPACE_SAFE:
        permissions.sandbox_auto_run = True
        permissions.sandbox_auto_write = True
        if not getattr(current_auth, "_workspace_safe_managed", False):
            ws = getattr(permissions, "workspace_root", None)
            if ws is not None:
                permissions.tier_authority = make_workspace_safe_write_authority(
                    ws, fallback=current_auth
                )
    else:
        permissions.sandbox_auto_run = False
        permissions.sandbox_auto_write = False
        if getattr(current_auth, "_workspace_safe_managed", False):
            permissions.tier_authority = getattr(current_auth, "_workspace_safe_previous", None)
    setattr(permissions, "workspace_safe_profile", prof.name)
    return prof


def apply_workspace_safe_to_engine(
    engine: Any,
    profile_name: str | WorkspaceSafeProfile,
) -> WorkspaceSafeProfile:
    """Apply ``standard`` or ``workspace_safe`` onto a live ``TurnEngine`` instance."""
    prof = (
        profile_name
        if isinstance(profile_name, WorkspaceSafeProfile)
        else get_workspace_safe_profile(profile_name)
    )
    permissions = getattr(engine, "permissions", None)
    if permissions is not None:
        apply_workspace_safe_to_permissions(permissions, prof)
    if hasattr(engine, "context_prune"):
        if prof.name == PROFILE_WORKSPACE_SAFE:
            if not hasattr(engine, "_workspace_safe_prev_context_prune"):
                setattr(engine, "_workspace_safe_prev_context_prune", bool(engine.context_prune))
            engine.context_prune = True
        else:
            prev = getattr(engine, "_workspace_safe_prev_context_prune", False)
            engine.context_prune = bool(prev)
            if hasattr(engine, "_workspace_safe_prev_context_prune"):
                delattr(engine, "_workspace_safe_prev_context_prune")
    setattr(engine, "workspace_safe_profile", prof.name)
    return prof


def detect_engine_profile(engine: Any) -> Optional[str]:
    """Read the effective profile name from a live engine, or ``None`` if unknown."""
    explicit = getattr(engine, "workspace_safe_profile", None)
    if isinstance(explicit, str) and explicit in PROFILES:
        return explicit
    permissions = getattr(engine, "permissions", None)
    if permissions is None:
        return None
    perm_explicit = getattr(permissions, "workspace_safe_profile", None)
    if isinstance(perm_explicit, str) and perm_explicit in PROFILES:
        return perm_explicit
    if (
        getattr(permissions, "sandbox_auto_run", False)
        and getattr(permissions, "sandbox_auto_write", False)
        and getattr(engine, "context_prune", False)
    ):
        return PROFILE_WORKSPACE_SAFE
    return PROFILE_STANDARD


def host_sandbox_available() -> bool:
    """Check whether macOS Seatbelt ``sandbox-exec`` is available on this host."""
    try:
        from .tools.local_sandbox import sandbox_available

        return bool(sandbox_available())
    except Exception:
        return False


__all__ = [
    "CREDENTIAL_ENV_PROGRAMS",
    "DESTRUCTIVE_PROGRAMS",
    "PROFILES",
    "PROFILE_STANDARD",
    "PROFILE_WORKSPACE_SAFE",
    "STANDARD_PROFILE",
    "VALID_PROFILES",
    "WORKSPACE_SAFE_PROFILE",
    "WorkspaceSafeDecision",
    "WorkspaceSafeProfile",
    "apply_workspace_safe_to_engine",
    "apply_workspace_safe_to_permissions",
    "detect_engine_profile",
    "evaluate_workspace_safe_action",
    "get_workspace_safe_profile",
    "host_sandbox_available",
    "is_credential_or_env_command",
    "is_destructive_delete_command",
    "is_path_inside_workspace",
    "is_sensitive_credential_path",
    "make_workspace_safe_write_authority",
    "normalize_profile_name",
]
