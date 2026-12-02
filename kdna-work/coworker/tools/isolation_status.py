"""What isolation a session would actually get on this machine, and how to refuse it.

``executor_policy`` *decides* which backend a session gets; the decision then travels as one JSON
line in the session record and in the audit. That is enough for a log reader and not enough for a
person: the product had no surface that answered **"if I run something now, does it run inside a
sandbox or not?"**, and the switch that refuses the unisolated fallback
(``[executor].interactive_fallback``) had no writer anywhere in the CLI or the GUI — so "the
fallback is visible and can be refused" was true of the code and false of the product.

This module is the reporting half, in one place, so a surface (CLI, GUI, a status route) can say
the same thing without re-deriving it:

* the **live** runtime probe (never a cached claim), the configured preference, and the decision
  ``select_backend`` would make right now — including ``fell_back`` and ``refused``;
* the exact configuration key that tightens it, named rather than described;
* and the honest scope of the macOS project sandbox we already own, because that profile covers
  **project sessions** and does not cover the general execution path — a reader must not take its
  existence as evidence that ordinary commands are sandboxed.

It reports; it does not enforce. Nothing here starts a container, changes a policy, or touches the
execution path — the decision it shows is the same call the session path makes, taken with the
same policy and the same probe.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

from .executor_policy import Backend, IsolationUnavailable, policy_from_env, select_backend

#: The configuration keys a person can use, with what each one does. Single-sourced so a CLI line,
#: a status payload and any future settings screen cannot drift into three descriptions.
CONFIG_KEYS: dict[str, str] = {
    "interactive_fallback": (
        "[executor].interactive_fallback = false — refuse the fallback instead of running "
        "unisolated (the key this report names whenever a session would actually fall back)"
    ),
    "unattended_local": (
        "[executor].unattended_local — scheduled / event / webhook work never falls back unless "
        "this is set true *and* a justification is recorded; false is the default and is stricter"
    ),
    "backend": "[executor].backend = container|local — pin the preference instead of probing",
}

#: Which key refuses which path. Kept as data for the same reason as the table above.
REFUSAL_KEY: dict[str, str] = {"interactive": "interactive_fallback", "unattended": "unattended_local"}

#: The exact key a person edits to refuse the interactive fallback, spelled the way it appears in
#: ``config.toml``. Its own constant because the sentence that names it must read as a key, not as
#: a key plus a value — the first version interpolated the whole "… = false" string and produced
#: "把 [executor].interactive_fallback = false 设为 false" (caught by running the real CLI).
TIGHTEN_KEY = "[executor].interactive_fallback"

_PROJECT_SANDBOX_SCOPE = (
    "项目会话（project_authority → ProjectExecutor）与一般本地回退（Track G · G3 ②）共用同一档生成器；"
    "容器后端不使用该档（它有自己的容器沙箱）"
)

#: Two limits of the sandboxed local fallback, named where a surface will render them instead of
#: being left for a reader to assume away.
SANDBOX_LIMITS: dict[str, str] = {
    "environment": (
        "本地回退**不再继承宿主环境**：档内命令只拿到白名单（PATH／HOME／TMPDIR／locale＋少数非交互变量），"
        "凭据形状的宿主变量被否决并从环境里去掉（被去掉的名字见 `decision.sandbox_env.dropped`）；"
        "命令因缺变量失败时，需要由宿主侧显式申请（凭据形状的申请会被拒并点名，见 `refused`）"
    ),
    "background": (
        "后台任务在档内被显式拒绝（档 deny setsid/setpgid，实测 start_new_session 失败）："
        "不退回不设限执行，要么前台跑，要么用容器后端"
    ),
}


def _sandbox_tools() -> dict[str, Any]:
    """Whether this machine has the macOS sandbox tool, and what it currently covers.

    Reported with its scope on purpose: the profile exists and is strict, but it is wired to
    project sessions, so its presence must not be read as "ordinary commands are sandboxed".
    """
    available = bool(shutil.which("sandbox-exec")) or Path("/usr/bin/sandbox-exec").is_file()
    return {
        "macos_sandbox_exec": available,
        "platform": sys.platform,
        "covered_scope": _PROJECT_SANDBOX_SCOPE,
        "limits": dict(SANDBOX_LIMITS),
    }


def _sentence(
    *,
    policy: Any,
    info: Any,
    decision: Optional[dict[str, Any]],
    refused: Optional[dict[str, Any]],
    refused_names: Optional[list[str]] = None,
) -> str:
    _refused_names = ", ".join(name for name in (refused_names or []) if name)
    runtime = f"{info.name or 'container'}" + (f" {info.version}" if info.version else "")
    if refused is not None:
        return (
            f"本机没有可用的容器运行时（{info.detail}），而政策不允许回退："
            f"执行会被拒绝，而不是以未隔离方式运行。"
        )
    if decision is None:
        return f"无法判定：{info.detail}"
    if decision.get("backend") == Backend.CONTAINER.value:
        return f"本机会用容器执行（{runtime}）：隔离可用。"
    if not decision.get("fell_back"):
        if decision.get("sandboxed_local"):
            text = (
                "政策把后端定为本地（[executor].backend = local）：不会尝试容器，但本地执行落在 "
                "macOS 沙箱里（默认无网络；可写范围＝本会话授权目录；后台任务会被显式拒绝）。"
            )
            if _refused_names:
                text += f"档内还会显式拒绝这些命令：{_refused_names}（理由与下一步见 sandbox_capabilities）。"
            return text
        return f"政策把后端定为本地（[executor].backend = local）：不会尝试容器，也不会隔离。"
    if decision.get("sandboxed_local"):
        text = (
            f"本机没有可用的容器运行时（{info.detail}）：这个会话会**落在 macOS 沙箱里**执行"
            f"（默认无网络；可写范围＝本会话授权目录；后台任务会被显式拒绝）。"
        )
        if _refused_names:
            text += f"档内还会显式拒绝这些命令：{_refused_names}（理由与下一步见 sandbox_capabilities）。"
        return text
    return (
        f"本机没有可用的容器运行时（{info.detail}）：**这个会话会以未隔离的本地方式执行**"
        f"（原因已在会话记录与审计里）。要改为拒绝，把 {TIGHTEN_KEY} 设为 false。"
    )


def isolation_status(
    *,
    probe: Optional[Any] = None,
    environ: Optional[Mapping[str, str]] = None,
    settings: Optional[Mapping[str, Any]] = None,
    unattended: bool = False,
    timeout_seconds: float = 5.0,
    workspace: str = "",
) -> dict[str, Any]:
    """The isolation a session would get right now, the refusal that tightens it, and the scope.

    ``probe`` defaults to the live host probe, resolved here (so a caller can inject one in a test
    without a container runtime). The probe runs at most once: the runtime fact it returns is also
    what ``select_backend`` is given, so the report and the decision cannot disagree.
    """
    policy = policy_from_env(environ, settings=settings)
    if probe is None:
        from .executor_container import probe_container_runtime

        info = probe_container_runtime(timeout=float(timeout_seconds))
        resolved_probe = lambda: info  # noqa: E731 — one live probe, reused by the decision
    else:
        info = probe()
        resolved_probe = lambda: info  # noqa: E731

    decision: Optional[dict[str, Any]] = None
    refused: Optional[dict[str, Any]] = None
    try:
        decision = select_backend(
            policy, unattended=bool(unattended), probe=resolved_probe
        ).to_dict()
    except IsolationUnavailable as exc:
        refused = {
            "reason": str(exc),
            "config_key": REFUSAL_KEY["unattended" if unattended else "interactive"],
            "unattended": bool(unattended),
        }
    # WG-08: what this sandbox refuses by name. Probed for real when a workspace is in hand (the
    # profile is built from it); with no workspace the report says so instead of guessing.
    gaps: list[dict[str, Any]] = []
    gaps_probed = False
    if decision is not None and decision.get("sandboxed_local") and workspace:
        from .local_sandbox import build_sandboxed_local_executor

        try:
            probe_executor = build_sandboxed_local_executor(cwd=workspace, roots=[(workspace, True)])
            gaps = probe_executor.sandbox_gaps
            gaps_probed = True
            probe_executor.close()
        except Exception:  # noqa: BLE001 — a report must not fail because the probe did
            gaps, gaps_probed = [], False
    if decision is not None and gaps:
        # Keep the report self-consistent: a real session's decision carries these gaps (adopted
        # from the executor), so the status page must not show a decision that claims none.
        decision = {**decision, "sandbox_gaps": [dict(gap) for gap in gaps]}
    return {
        "platform": sys.platform,
        "preferred": policy.preferred.value,
        "interactive_local_fallback_allowed": bool(policy.allow_interactive_local_fallback),
        "unattended_local_fallback_allowed": bool(policy.allow_unattended_local_fallback),
        "unattended": bool(unattended),
        "runtime": {
            "available": bool(info.available),
            "name": info.name,
            "version": info.version,
            "detail": info.detail,
        },
        "decision": decision,
        "refused": refused,
        "sandbox_tools": _sandbox_tools(),
        "sandbox_capabilities": {
            "probed": gaps_probed,
            "workspace": str(workspace or ""),
            "refused": gaps,
            "note": (
                "档内拒绝的能力：这些命令会被**显式拒绝**（不发车、不绕过沙箱、不继承宿主凭据），"
                "拒绝理由带实测细节与下一步；没有 workspace 时报告只说明「未探测」而不猜。"
            ),
        },
        "config_keys": dict(CONFIG_KEYS),
        "text": _sentence(
            policy=policy,
            info=info,
            decision=decision,
            refused=refused,
            refused_names=[str(gap.get("capability") or "") for gap in gaps],
        ),
    }
