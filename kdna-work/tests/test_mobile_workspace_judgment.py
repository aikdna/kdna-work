"""Wave E · Pillar E4: mobile workspace judgment persistence & pinned 0.46.0 native KDNA tests.

Verifies:
  1. Mobile-dispatched tasks running under an active workspace judgment asset persist
     sanitized execution-time ``workspace_judgment`` metadata (never body text) on
     ``TaskRecord``, and ``task_detail_view()`` projects ``mode="workspace_active"``
     with ``asset`` and ``adopted`` coordinates — surviving workspace deactivation and
     process restart.
  2. Desktop tasks without explicit ``selection`` retain ``mode="legacy"`` (preserving
     ``test_task_judgment.py`` and GUI invariants) while attaching ``workspace_active``.
  3. Old workspace ``.kdna`` inspection/validation/plan-load/load/activation/status/MCP
     route exclusively through Python Core (0.1/0.5) or pinned ``kdna_native`` (0.46.0),
     NEVER falling back to global PATH ``kdna`` (0.36.0) or ``npx --yes``, and preserving
     any previously active workspace asset on failure.
  4. Real offline ``0.46.0`` CLI end-to-end verification activating all three official
     ``0.6.0`` Chinese ``.kdna`` assets via ``KdnaActivationStore.activate()`` and running
     a mobile-dispatched task under one of them.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from coworker import kdna_mcp
from coworker.events import Event, EventType
from coworker.kdna_injection import (
    _COMPACT_MAX_CHARS,
    _COMPACT_TAIL_ANCHOR,
    _FULL_TAIL_ANCHOR,
    _MAX_CHARS,
    active_asset_meta,
    active_capsule_block,
    active_capsule_context,
    render_compact_block,
)
from coworker.mobile_relay import encode_task_payload
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.server import create_app
from coworker.server.manager import SessionManager
from coworker.task_runner import TaskRunner
from coworker.tasks import (
    MODE_WORKSPACE_ACTIVE,
    TASK_SOURCE_DESKTOP,
    TASK_SOURCE_MOBILE,
    DispatchedTaskStore,
    TaskRecord,
    new_task_id,
    sanitize_workspace_judgment,
    task_detail_view,
    task_item_id,
    task_result_view,
    validate_workspace_judgment,
)
from coworker.tools import kdna as kdna_tools_mod
from coworker.tools import kdna_core, kdna_native
from coworker.tools.kdna_activation import KdnaActivationStore

STANDIN_SAMPLE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "native-060-samples"
    / "kdna-human-writing-system-1.0.1.zh-CN.kdna"
)

OFFICIAL_060_ASSETS = (
    ("kdna-human-writing-system-1.0.1.zh-CN.kdna", "asset:human-writing-system", "1.0.1", "「活人感写作」判断系统", 22),
    ("kdna-code-review-system-1.0.2.zh-CN.kdna", "asset:code-review-system", "1.0.2", "「代码审查」判断系统", 22),
    ("kdna-whitepaper-2.2.2.zh-CN.kdna", "asset:kdna-whitepaper", "2.2.2", "AIKDNA白皮书", 44),
)


class _StubProvider(ProviderClient):
    def __init__(self, reply: str = "stub-model: mobile workspace judgment completed") -> None:
        self.reply = reply
        self.calls: list[list[dict[str, Any]]] = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append(list(messages))
        return AssistantTurn(text=self.reply)

    def capabilities(self, model):
        return ModelCapabilities()


def _install_poisoned_path_kdna(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a canary ``kdna`` binary first on PATH to prove it is NEVER executed."""
    marker = tmp_path / "global-036-kdna-was-invoked"
    bin_dir = tmp_path / "poison-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    poison = bin_dir / "kdna"
    poison.write_text(f"#!/bin/sh\ntouch {marker}\necho '0.36.0' >&2\nexit 99\n", encoding="utf-8")
    poison.chmod(poison.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return marker


def _manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    workspace: Path,
    provider: ProviderClient,
) -> SessionManager:
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("KDNWORK_EDGE_MODE", "plain")
    (state / "prefs.json").write_text(
        json.dumps({"scratch_base": str(tmp_path / "sessions"), "onboarding": {"completed": True}}),
        encoding="utf-8",
    )
    workspace.mkdir(parents=True, exist_ok=True)
    return SessionManager(workspace=workspace, data_dir=state, provider=provider)


def _pair_mobile(manager: SessionManager) -> tuple[dict[str, Any], dict[str, Any]]:
    challenge = manager.begin_device_pairing()
    submitted = manager.submit_device_pairing(
        pairing_id=challenge["pairing_id"],
        code=challenge["code"],
        device_name="随身手机",
        platform="ios",
    )
    assert submitted["ok"], submitted
    decided = asyncio.run(manager.decide_device_pairing(challenge["pairing_id"], approve=True))
    assert decided["ok"], decided
    return dict(decided["device"]), dict(decided["credentials"])


def _mobile_task_frame(device: dict[str, Any], creds: dict[str, Any], task_id: str, text: str) -> dict[str, Any]:
    return {
        "provider": "mobile",
        "kind": "answer",
        "device_id": device["device_id"],
        "device_token": creds["access_token"],
        "item_id": task_item_id(task_id),
        "resolution": encode_task_payload(task_id=task_id, text=text, nonce=f"nonce-{task_id}"),
        "revision": 1,
        "client_nonce": f"nonce-{task_id}",
    }


async def _wait_terminal(manager: SessionManager, task_id: str, *, timeout: float = 10.0) -> TaskRecord:
    deadline = time.time() + timeout
    while time.time() < deadline:
        rec = manager.tasks.get(task_id)
        if rec is not None and rec.state in {"answered", "failed", "cancelled", "taken_over"}:
            return rec
        await asyncio.sleep(0.03)
    raise AssertionError(f"task {task_id} did not finish: {manager.tasks.get(task_id)}")


def _all_keys(obj: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        keys.update(obj.keys())
        for v in obj.values():
            keys.update(_all_keys(v))
    elif isinstance(obj, list):
        for v in obj:
            keys.update(_all_keys(v))
    return keys


# --------------------------------------------------------------------------- #
# 1. TaskRecord + DispatchedTaskStore workspace_judgment invariants
# --------------------------------------------------------------------------- #


def test_workspace_judgment_rejects_body_and_stays_private_outside_detail(tmp_path: Path) -> None:
    for bad in (
        {"asset_id": "a", "content": "secret body"},
        {"asset_id": "a", "body": "secret body"},
        {"asset_id": "a", "capsule": {}},
        {"asset_id": "a", "adopted": [{"section": "axioms", "index": 1, "digest": "abc", "text": "body"}]},
        {"version": "1.0.0"},  # missing asset_id and title
    ):
        with pytest.raises(ValueError, match="invalid_workspace_judgment"):
            TaskRecord(task_id="t0123456789ab", text="检查一下", workspace_judgment=bad)

    path = tmp_path / "tasks.json"
    store = DispatchedTaskStore(path)
    tid = new_task_id()
    store.accept(task_id=tid, text="手机发来的任务", device_id="dev-1", device_name="手机", source=TASK_SOURCE_MOBILE)
    store.record_workspace_judgment(
        tid,
        {
            "asset_id": "asset:demo",
            "title": "演示判断",
            "version": "1.0.0",
            "digest": "sha256:deadbeef",
            "path": "/tmp/demo.kdna",
            "adopted": [
                {"section": "judgments", "index": 1, "digest": "0123456789ab", "judgment_id": "j:1", "text": "MUST STRIP"},
            ],
            "body": "MUST STRIP",
            "content": "MUST STRIP",
        },
        session_id=f"__task__{tid}",
    )

    reloaded = DispatchedTaskStore(path).get(tid)
    assert reloaded is not None
    assert reloaded.workspace_judgment is not None
    assert "body" not in reloaded.workspace_judgment
    assert "content" not in reloaded.workspace_judgment
    assert "text" not in reloaded.workspace_judgment["adopted"][0]
    assert "workspace_judgment" not in reloaded.view()
    assert "workspace_judgment" not in task_result_view(reloaded)

    detail = task_detail_view(reloaded)
    assert "workspace_judgment" not in detail
    assert detail["judgment"]["mode"] == MODE_WORKSPACE_ACTIVE
    assert detail["judgment"]["legacy"] is False
    assert detail["judgment"]["asset"]["asset_id"] == "asset:demo"
    assert detail["judgment"]["asset"]["title"] == "演示判断"
    assert detail["judgment"]["asset"]["digest"] == "sha256:deadbeef"
    assert len(detail["judgment"]["adopted"]) == 1
    assert detail["judgment"]["adopted"][0] == {
        "section": "judgments",
        "index": 1,
        "digest": "0123456789ab",
        "judgment_id": "j:1",
    }
    assert not ({"body", "content", "capsule", "envelope"} & _all_keys(detail))


def test_desktop_record_without_selection_keeps_legacy_mode_with_workspace_active(tmp_path: Path) -> None:
    store = DispatchedTaskStore(tmp_path / "tasks.json")
    tid = new_task_id()
    store.accept(task_id=tid, text="桌面旧模式任务", device_id="", source=TASK_SOURCE_DESKTOP)
    store.record_workspace_judgment(
        tid,
        {
            "asset_id": "kdna:example:content-review",
            "title": "Content Review Judgment",
            "version": "1.0.0",
            "adopted": [{"section": "axioms", "index": 1, "digest": "aaaaaaaaaaaa"}],
        },
        session_id=f"__task__{tid}",
    )
    detail = task_detail_view(store.get(tid))
    # Backward-compat invariant for test_task_judgment.py and TasksView.test.tsx:
    assert detail["judgment"]["mode"] == "legacy"
    assert detail["judgment"]["legacy"] is True
    assert detail["judgment"]["workspace_active"]["asset_id"] == "kdna:example:content-review"
    assert len(detail["judgment"]["adopted"]) == 1


@pytest.mark.usefixtures("offline_046_cli")
def test_mobile_dispatch_persists_runtime_workspace_judgment_across_deactivation_and_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    activation = KdnaActivationStore(ws).activate(str(STANDIN_SAMPLE), confirmed=True)
    assert activation["ok"] is True, activation
    task_prompt = "用当前工作区判断审一下这份稿子"
    _, expected_meta = active_capsule_context(ws, query=task_prompt)
    assert expected_meta and expected_meta["adopted"]
    assert expected_meta["file_sha256"] == hashlib.sha256(STANDIN_SAMPLE.read_bytes()).hexdigest()

    provider = _StubProvider()
    manager = _manager(tmp_path, monkeypatch, workspace=ws, provider=provider)
    device, creds = _pair_mobile(manager)
    task_id = new_task_id()

    async def scenario() -> TaskRecord:
        res = await manager.accept_mobile_frame(
            _mobile_task_frame(device, creds, task_id, task_prompt)
        )
        assert res["ok"] is True, res
        finished = await _wait_terminal(manager, task_id)
        async with asyncio.timeout(3):
            while manager.inbox.get(task_item_id(task_id)) is None:
                await asyncio.sleep(0.01)
        return finished

    finished = asyncio.run(scenario())
    assert finished.state == "answered"
    assert finished.judgment_binding is None
    assert finished.workspace_judgment is not None

    detail_before = manager.task_detail(task_id)["task"]
    assert detail_before["judgment"]["mode"] == MODE_WORKSPACE_ACTIVE
    assert detail_before["judgment"]["legacy"] is False
    assert detail_before["judgment"]["asset"]["asset_id"] == expected_meta["asset_id"]
    assert detail_before["judgment"]["asset"]["version"] == expected_meta["version"]
    assert detail_before["judgment"]["adopted"] == expected_meta["adopted"]

    item_url = f"/mobile/inbox/items/{task_item_id(task_id)}/body"
    device_headers = {"Authorization": f"Bearer {creds['access_token']}"}
    client = TestClient(create_app(manager))
    legacy = client.get(item_url, headers=device_headers)
    assert legacy.json() == {
        "ok": True, "item_id": task_item_id(task_id), "revision": 1,
        "body": provider.reply, "source": "desktop",
    }
    assert client.get(item_url + "?include_judgment=true", headers=device_headers).content == legacy.content
    result = client.get(item_url + "?include_judgment=1", headers=device_headers)
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    payload = result.json()
    assert payload["body"] == provider.reply
    assert payload["judgment"] == {
        "mode": MODE_WORKSPACE_ACTIVE,
        "asset_id": expected_meta["asset_id"],
        "asset_version": expected_meta["version"],
        "file_sha256": expected_meta["file_sha256"],
        "items": expected_meta["adopted"],
    }

    # Deactivate workspace asset and simulate desktop restart (new SessionManager).
    KdnaActivationStore(ws).deactivate()
    assert active_asset_meta(ws) is None

    restarted = SessionManager(workspace=ws, data_dir=tmp_path / "state", provider=_StubProvider())
    detail_after = restarted.task_detail(task_id)["task"]
    assert detail_after["judgment"]["mode"] == MODE_WORKSPACE_ACTIVE
    assert detail_after["judgment"]["asset"]["asset_id"] == expected_meta["asset_id"]
    assert detail_after["judgment"]["adopted"] == expected_meta["adopted"]
    assert TestClient(create_app(restarted)).get(
        item_url + "?include_judgment=1", headers=device_headers,
    ).json() == payload


def test_capsule_omits_file_sha256_for_mixed_native_reads() -> None:
    first = {"attested": {"A": "sha256:" + "a" * 64}}
    second = {"attested": {"A": "sha256:" + "b" * 64}}
    assert kdna_core._project_native_capsule("compact", first, first, {})["file_sha256"] == "a" * 64
    assert "file_sha256" not in kdna_core._project_native_capsule("compact", first, second, {})
    assert "file_sha256" not in kdna_core._project_native_capsule("compact", {"attested": {"C": "sha256:" + "c" * 64}}, None, {})


def test_task_runner_captures_turn_start_kdna_even_without_prepopulated_engine_attr(tmp_path: Path) -> None:
    store = DispatchedTaskStore(tmp_path / "tasks.json")
    tid = new_task_id()
    store.accept(task_id=tid, text="手机任务", device_id="d1", device_name="手机", source=TASK_SOURCE_MOBILE)

    class _FakeEngine:
        kdna_active = None
        provenance = None
        audit_context = {}

        def __init__(self) -> None:
            self.messages = [{"role": "assistant", "content": "已完成核对"}]

        async def run(self, text: str):
            yield Event(
                EventType.TURN_START,
                {
                    "input": text,
                    "kdna": {
                        "asset_id": "asset:turn-start-only",
                        "title": "事件携带判断",
                        "version": "1.2.3",
                        "adopted": [{"section": "judgments", "index": 1, "digest": "1234567890ab"}],
                    },
                },
            )
            yield Event(EventType.TURN_END, {"status": "completed"})

    class _FakeManager:
        def __init__(self) -> None:
            self._engines: dict[str, Any] = {}
            self.session_store = type("_S", (), {"assistant_binding": lambda *a: None, "set_origin": lambda *a: None})()

        def try_mark_running(self, sid: str) -> bool:
            return True

        def mark_idle(self, sid: str, **kwargs: Any) -> None:
            return None

        def get_engine(self, sid: str, **kwargs: Any) -> Any:
            return _FakeEngine()

        async def broadcast_session(self, sid: str, payload: dict[str, Any]) -> None:
            return None

        def save(self, sid: str, engine: Any) -> None:
            return None

        def _artifact_target(self, sid: str, link: str, **kwargs: Any):
            return None, None

    runner = TaskRunner(_FakeManager(), store)
    result = asyncio.run(runner.run(tid))
    assert result.state == "answered"
    detail = task_detail_view(result)
    assert detail["judgment"]["mode"] == MODE_WORKSPACE_ACTIVE
    assert detail["judgment"]["asset"]["asset_id"] == "asset:turn-start-only"
    assert len(detail["judgment"]["adopted"]) == 1


# --------------------------------------------------------------------------- #
# 2. Zero silent fallback to global PATH kdna (0.36.0) + preservation on failure
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("offline_046_cli")
def test_never_falls_back_to_global_path_kdna_and_preserves_active_workspace_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canary = _install_poisoned_path_kdna(tmp_path, monkeypatch)

    # Seed an already-active 0.6.0 workspace asset first while the pinned CLI is available.
    ws = tmp_path / "ws"
    ws.mkdir()
    store = KdnaActivationStore(ws)
    seed = store.activate(str(STANDIN_SAMPLE), confirmed=True)
    assert seed["ok"] is True, seed
    active_before = store.get_active()
    assert active_before is not None

    # Now remove the pinned CLI and verify zero fallback to poisoned PATH `kdna`.
    monkeypatch.delenv(kdna_native.ENV_CLI_JS, raising=False)
    monkeypatch.setattr(kdna_native, "DEFAULT_CLI_JS", tmp_path / "missing-native" / "cli.js")

    # Build a synthetic 0.6.0-looking zip container so Python Core is bypassed.
    import zipfile

    fake_060 = ws / "synthetic-060.kdna"
    with zipfile.ZipFile(fake_060, "w") as zf:
        zf.writestr("kdna.json", json.dumps({"format_version": "0.6.0", "asset_id": "asset:x", "version": "1.0.0"}))
        zf.writestr("sections/pack-0.kdnab", b"placeholder")

    # None of these may touch the poisoned PATH `kdna` binary or `npx --yes`.
    for fn in (
        lambda: kdna_core.inspect(str(fake_060), workspace=str(ws)),
        lambda: kdna_core.validate(str(fake_060), workspace=str(ws)),
        lambda: kdna_core.plan_load(str(fake_060), workspace=str(ws)),
        lambda: kdna_core.load(str(fake_060), workspace=str(ws)),
    ):
        res = fn()
        assert res["ok"] is False
        assert res["engine"] == "kdna-native"
        assert res["error"] == "KDNA_CLI_UNAVAILABLE"
        assert kdna_native.CLI_VERSION in res["message"]

    # Failed activation must preserve the existing active workspace asset intact!
    failed = store.activate(str(fake_060), confirmed=True)
    assert failed["ok"] is False
    assert kdna_native.CLI_VERSION in str(failed.get("message") or "")
    assert store.get_active() == active_before

    # Agent tool kdna_unpack, MCP readiness, and /v1/kdna/status also refuse PATH kdna.
    tools_by_name = {t.__name__: t for t in kdna_tools_mod.kdna_tools(workspace=str(ws))}
    unpack_res = tools_by_name["kdna_unpack"](str(fake_060), str(tmp_path / "out"))
    assert unpack_res["ok"] is False
    assert unpack_res["error"] == "KDNA_CLI_UNAVAILABLE"

    readiness = kdna_mcp.assess_readiness(ws)
    assert readiness["cli_version"] is None
    assert readiness["checks"]["kdna_cli"]["ok"] is False

    manager = _manager(tmp_path, monkeypatch, workspace=ws, provider=_StubProvider())
    client = TestClient(create_app(manager))
    status_res = client.get("/v1/kdna/status").json()
    assert status_res["cli"]["kdna"]["available"] is False
    assert status_res["cli"]["kdna"]["command"] == []
    assert status_res["cli"]["kdna"]["error"] == "KDNA_CLI_UNAVAILABLE"

    assert not canary.exists(), "global PATH kdna (0.36.0) must NEVER be invoked!"


# --------------------------------------------------------------------------- #
# 3. Real offline 0.46.0 CLI verification on all three official 0.6.0 Chinese assets
# --------------------------------------------------------------------------- #


def _resolve_official_sample(official_060_samples: Path, filename: str) -> Path:
    candidate = official_060_samples / filename
    if candidate.is_file():
        return candidate
    return Path(__file__).resolve().parents[1] / "coworker" / "data" / "samples" / filename


@pytest.mark.usefixtures("offline_046_cli")
@pytest.mark.parametrize(
    ("filename", "expected_asset_id", "expected_version", "expected_title", "expected_count"),
    OFFICIAL_060_ASSETS,
)
def test_real_0460_cli_activates_all_three_official_060_chinese_assets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    official_060_samples: Path,
    filename: str,
    expected_asset_id: str,
    expected_version: str,
    expected_title: str,
    expected_count: int,
) -> None:
    asset_path = _resolve_official_sample(official_060_samples, filename)
    assert asset_path.is_file()

    canary = _install_poisoned_path_kdna(tmp_path, monkeypatch)

    # Direct kdna_native.validate() exposes pinned component versions.
    validated_native = kdna_native.validate(str(asset_path))
    assert validated_native["ok"] is True, validated_native
    assert validated_native["versions"]["cli_version"] == kdna_native.CLI_VERSION

    # Unified kdna_core routes 0.6.0 exclusively through pinned kdna_native.
    validated_core = kdna_core.validate(str(asset_path))
    assert validated_core["ok"] is True, validated_core
    assert validated_core["engine"] == "kdna-native"
    assert validated_core["validation"]["overall_valid"] is True
    assert validated_core["versions"]["cli_version"] == kdna_native.CLI_VERSION

    planned = kdna_core.plan_load(str(asset_path))
    assert planned["ok"] is True, planned
    assert planned["engine"] == "kdna-native"
    assert planned["plan"]["can_load_now"] is True
    # @aikdna/kdna-cli >= 0.47.10 removed mandatory --allow-read friction on explicit
    # file-path reads, so plan_load's catalog probe succeeds directly and returns catalog.
    assert planned["plan"]["requires_read_consent"] is False
    assert planned["plan"]["read_gate"]["status"] == "catalog_only"
    assert len(planned["plan"]["catalog"]) == expected_count
    assert planned["plan"]["judgment_count"] == expected_count

    # Full workspace activation succeeds 100% via KdnaActivationStore.activate().
    ws = tmp_path / "ws"
    ws.mkdir()
    store = KdnaActivationStore(ws)
    activated = store.activate(str(asset_path), confirmed=True)
    assert activated["ok"] is True, activated
    assert activated["engine"] == "kdna-native"
    assert activated["versions"]["cli_version"] == kdna_native.CLI_VERSION

    rec = activated["activation"]
    assert rec["asset_id"] == expected_asset_id
    assert rec["version"] == expected_version
    assert rec["title"] == expected_title
    assert isinstance(rec["digest"], str) and rec["digest"].startswith("sha256:")
    assert rec["capsule_summary"]["native_read"]["bodies_loaded"] is True
    assert len(rec["capsule_summary"]["context"]["judgments"]) == expected_count

    # Prompt injection (full + compact) and adopted coordinates work cleanly on 0.6 judgments[].
    full_block = active_capsule_block(ws, compact=False)
    compact_block = active_capsule_block(ws, compact=True)
    ctx = rec["capsule_summary"]["context"]
    assert expected_asset_id in full_block
    assert "**Judgments:**" in full_block
    assert "**Boundaries (do not cross):**" in full_block
    assert expected_asset_id in compact_block
    assert "**Judgments:**" in compact_block
    assert "**Boundaries (do not cross):**" in compact_block
    # E4-P1-4 invariants on real 0.6.0 assets:
    assert len(full_block) <= _MAX_CHARS
    assert len(compact_block) <= _COMPACT_MAX_CHARS
    assert len(compact_block) < len(full_block), (
        f"compact ({len(compact_block)}) must be strictly shorter than full ({len(full_block)})"
    )
    assert "(capsule truncated)" not in compact_block
    assert full_block.endswith(_FULL_TAIL_ANCHOR)
    assert compact_block.endswith(_COMPACT_TAIL_ANCHOR)
    assert full_block.index("**Boundaries (do not cross):**") < full_block.index("**Judgments:**")
    assert compact_block.index("**Boundaries (do not cross):**") < compact_block.index("**Judgments:**")
    for boundary in ctx.get("boundaries") or []:
        assert boundary in full_block
        assert boundary in compact_block
    for misuse_item in ctx.get("misuse") or []:
        assert misuse_item in full_block
        assert misuse_item in compact_block

    meta = active_asset_meta(ws)
    assert meta is not None
    assert meta["asset_id"] == expected_asset_id
    assert meta["title"] == expected_title
    assert meta["version"] == expected_version
    assert meta["path"] == str(asset_path.resolve())
    judgment_coords = [c for c in meta["adopted"] if c["section"] == "judgments"]
    assert len(judgment_coords) == expected_count
    assert all(c.get("judgment_id") and len(c["digest"]) == 12 for c in judgment_coords)

    assert not canary.exists(), "global PATH kdna (0.36.0) must NEVER be invoked!"


@pytest.mark.usefixtures("offline_046_cli")
def test_real_0460_cli_status_mcp_and_mobile_dispatch_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, official_060_samples: Path,
) -> None:
    asset_path = official_060_samples / OFFICIAL_060_ASSETS[0][0]
    assert asset_path.is_file()

    canary = _install_poisoned_path_kdna(tmp_path, monkeypatch)

    ws = tmp_path / "ws"
    ws.mkdir()
    activated = KdnaActivationStore(ws).activate(str(asset_path), confirmed=True)
    assert activated["ok"] is True, activated

    provider = _StubProvider("按活人感写作判断系统完成初稿核查。")
    manager = _manager(tmp_path, monkeypatch, workspace=ws, provider=provider)
    client = TestClient(create_app(manager))

    # /v1/kdna/status and kdna_mcp both report pinned 0.47.1.
    status_payload = client.get("/v1/kdna/status").json()
    assert status_payload["cli"]["kdna"]["available"] is True
    assert status_payload["cli"]["kdna"]["cli_version"] == kdna_native.CLI_VERSION
    readiness = kdna_mcp.assess_readiness(ws)
    assert readiness["cli_version"] == kdna_native.CLI_VERSION
    assert readiness["checks"]["kdna_cli"]["ok"] is True

    # The mobile task receipts describe the judgments in its bounded model prompt.
    device, creds = _pair_mobile(manager)
    task_id = new_task_id()

    async def scenario() -> TaskRecord:
        res = await manager.accept_mobile_frame(
            _mobile_task_frame(device, creds, task_id, "帮我看看这段文字有没有AI味")
        )
        assert res["ok"] is True, res
        return await _wait_terminal(manager, task_id)

    finished = asyncio.run(scenario())
    assert finished.state == "answered"

    # Provider outbound request actually received the injected 0.6.0 judgments
    # in the per-turn ephemeral tail while slot-0 system stayed free of query-bound capsule text.
    from coworker.engine import split_cache_prefix

    stable_prefix, ephemeral_tail = split_cache_prefix(provider.calls[0])
    sys_prompt = next(m["content"] for m in stable_prefix if m.get("role") == "system")
    assert "## Active KDNA judgment asset" not in sys_prompt
    tail_prompt = "\n".join(str(m.get("content") or "") for m in ephemeral_tail)
    assert "asset:human-writing-system" in tail_prompt
    assert "**Judgments:**" in tail_prompt

    # Task detail reports mode="workspace_active" with Chinese title, digest, and coordinates.
    detail = client.get(f"/v1/tasks/{task_id}").json()["task"]
    assert detail["judgment"]["mode"] == MODE_WORKSPACE_ACTIVE
    assert detail["judgment"]["asset"]["asset_id"] == "asset:human-writing-system"
    assert detail["judgment"]["asset"]["title"] == "「活人感写作」判断系统"
    assert detail["judgment"]["asset"]["digest"].startswith("sha256:")
    assert detail["judgment"]["workspace_active"]["file_sha256"] == hashlib.sha256(asset_path.read_bytes()).hexdigest()
    rendered_selected_ids = re.findall(r"^\d+\. \[(judgment:[^\]\n]+)\] ", tail_prompt, flags=re.MULTILINE)
    rendered_related_section = (
        tail_prompt.split("**Related brake judgments:**", 1)[1].split("\n\n", 1)[0]
        if "**Related brake judgments:**" in tail_prompt
        else ""
    )
    rendered_related_ids = re.findall(
        r"^- \[(judgment:[^\]\n]+)\] ", rendered_related_section, flags=re.MULTILINE
    )
    rendered_ids = rendered_selected_ids + [
        rid for rid in rendered_related_ids if rid not in rendered_selected_ids
    ]
    judgment_coords = [c for c in detail["judgment"]["adopted"] if c["section"] == "judgments"]
    assert 0 < len(rendered_selected_ids) < 22
    assert 0 < len(rendered_ids) < 22
    assert [c["judgment_id"] for c in judgment_coords] == rendered_ids
    assert not ({"content", "body", "envelope"} & _all_keys(detail["judgment"]))

    assert not canary.exists(), "global PATH kdna (0.36.0) must NEVER be invoked!"


# --------------------------------------------------------------------------- #
# 4. Adversarial regressions: E4-P1-3, E4-P1-4, E4-P2-1
# --------------------------------------------------------------------------- #


def test_sanitize_workspace_judgment_blocks_non_string_and_control_char_leakage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E4-P1-3: non-string objects in captured_at/session_id/scalars are NEVER str()-flattened."""
    malicious_meta = {
        "asset_id": "asset:demo\x00\x1b[31m\u202e",
        "title": "标题\r\n伪造行" + "A" * 400,
        "version": {"leaked_version": "SECRET_VER"},
        "digest": ["SECRET_DIGEST"],
        "path": {"leaked_path": "SECRET_PATH"},
        "captured_at": {"leaked_body": "TOP_SECRET"},
        "session_id": {"leaked_sid": "SECRET_SID"},
        "adopted": [
            {"section": "judgments", "index": 1, "digest": "0123456789ab", "judgment_id": {"leak": "SECRET_JID"}},
            {"section": "axioms\x00", "index": 2, "digest": "abcdef012345"},
        ],
    }

    sanitized = sanitize_workspace_judgment(
        malicious_meta,
        session_id={"kwarg_leak": "SECRET_KWARG_SID"},  # type: ignore[arg-type]
        captured_at=["SECRET_KWARG_TS"],  # type: ignore[arg-type]
    )
    assert sanitized is not None
    dumped = json.dumps(sanitized, ensure_ascii=False)
    for forbidden in ("TOP_SECRET", "SECRET_SID", "SECRET_VER", "SECRET_DIGEST", "SECRET_PATH", "SECRET_JID", "SECRET_KWARG"):
        assert forbidden not in dumped
    assert "\x00" not in dumped and "\x1b" not in dumped and "\u202e" not in dumped
    assert len(sanitized["title"]) <= 256
    assert len(sanitized["captured_at"]) <= 64
    assert "session_id" not in sanitized

    # Length capping on string captured_at / session_id as well.
    long_sanitized = sanitize_workspace_judgment(
        {"asset_id": "asset:long", "captured_at": "2" * 200, "session_id": "s" * 300}
    )
    assert long_sanitized is not None
    assert len(long_sanitized["captured_at"]) == 64
    assert len(long_sanitized["session_id"]) == 128

    # End-to-end persistence + GET /v1/tasks/{id} never leaks TOP_SECRET.
    ws = tmp_path / "ws"
    manager = _manager(tmp_path, monkeypatch, workspace=ws, provider=_StubProvider())
    tid = new_task_id()
    manager.tasks.accept(
        task_id=tid, text="手机任务", device_id="dev-1", device_name="手机", source=TASK_SOURCE_MOBILE
    )
    manager.tasks.record_workspace_judgment(
        tid,
        {"asset_id": "asset:demo", "captured_at": {"leaked_body": "TOP_SECRET"}},
    )
    client = TestClient(create_app(manager))
    resp = client.get(f"/v1/tasks/{tid}")
    assert resp.status_code == 200
    assert "TOP_SECRET" not in resp.text
    assert "TOP_SECRET" not in (tmp_path / "state" / "tasks.json").read_text(encoding="utf-8")

    # validate_workspace_judgment rejects oversized / control-char tampered records directly.
    for bad in (
        {"asset_id": "a", "captured_at": "x" * 65},
        {"asset_id": "a", "session_id": "s" * 129},
        {"asset_id": "a", "captured_at": "2026-01-01\x00bad"},
        {"asset_id": "a", "title": "bad\x1b[31m"},
    ):
        with pytest.raises(ValueError, match="invalid_workspace_judgment"):
            validate_workspace_judgment(bad)


def test_injection_preserves_boundaries_misuse_and_tail_anchor_under_25x300_axioms(
    tmp_path: Path,
) -> None:
    """E4-P1-4: 25×300-char axioms must NEVER truncate boundaries, misuse warnings, or tail anchors."""
    boundaries = [
        "BOUNDARY_ALPHA: 绝不可绕过所有权与审批门禁（此边界必须完整保留）",
        "BOUNDARY_BETA: 绝不可把未核证的外部文本包装成已验证结论（此边界必须完整保留）",
    ]
    misuse = [
        "MISUSE_ALPHA: 禁止在缺少输入证据时直接套用该判断系统强行给结论",
        "MISUSE_BETA: 禁止把风格建议当成安全或法律合规裁决依据",
    ]
    axioms = [
        {
            "one_sentence": f"公理{i:02d}：" + ("核心判断陈述与展开约束内容" * 24),
            "full_statement": f"公理{i:02d}详述：" + ("极其冗长的辅助解释段落" * 30),
        }
        for i in range(1, 26)
    ]
    record = {
        "state": "active",
        "asset_id": "asset:stress:25x300",
        "identity": {
            "asset_id": "asset:stress:25x300",
            "version": "1.0.0",
            "digest": "sha256:abcdef0123456789",
        },
        "capsule_summary": {
            "context": {
                "highest_question": "这份方案是否满足发布准入标准？",
                "axioms": axioms,
                "boundaries": boundaries,
                "misuse": misuse,
            }
        },
    }
    state_dir = tmp_path / ".coworker"
    state_dir.mkdir(parents=True)
    (state_dir / "kdna-activation.json").write_text(
        json.dumps({"assets": {"/tmp/stress.kdna": record}, "active": "/tmp/stress.kdna"}),
        encoding="utf-8",
    )

    full_block = active_capsule_block(tmp_path, compact=False)
    compact_block = active_capsule_block(tmp_path, compact=True)
    compact_direct = render_compact_block(record, two_step=True)
    assert compact_block == compact_direct

    assert len(full_block) <= _MAX_CHARS
    assert len(compact_block) <= _COMPACT_MAX_CHARS
    assert len(compact_block) < len(full_block)
    assert "(capsule truncated)" not in compact_block

    for block, tail in ((full_block, _FULL_TAIL_ANCHOR), (compact_block, _COMPACT_TAIL_ANCHOR)):
        for b in boundaries:
            assert b in block
        for m in misuse:
            assert m in block
        assert block.endswith(tail)
        assert block.index("**Boundaries (do not cross):**") < block.index("**Axioms:**")
        assert block.index("**Misuse warnings (avoid):**") < block.index("**Axioms:**")


def test_kdna_core_resolve_cmd_blocks_poisoned_path_kdna(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E4-P2-1: kdna_core._resolve_cmd('kdna', ...) must never return poisoned PATH kdna."""
    canary = _install_poisoned_path_kdna(tmp_path, monkeypatch)
    monkeypatch.delenv(kdna_native.ENV_CLI_JS, raising=False)
    monkeypatch.setattr(kdna_native, "DEFAULT_CLI_JS", tmp_path / "missing" / "cli.js")

    with pytest.raises(kdna_native.KdnaNativeError) as exc:
        kdna_core._resolve_cmd("kdna", "@aikdna/kdna-cli")
    assert exc.value.code == "KDNA_CLI_UNAVAILABLE"

    # Legacy test_kdna_tools.py non-kdna probes stay intact.
    assert kdna_core._resolve_cmd("sh", "@x/y") == ["sh"]
    assert kdna_core._resolve_cmd("kdna-definitely-not-xyz", "@aikdna/kdna-cli")[:2] == ["npx", "--yes"]
    assert not canary.exists()


def test_kdna_unpack_0471_and_retired_studio_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """kdna_unpack gives structured unsupported error on 0.47.1; retired studio tools are removed."""
    ws = tmp_path / "ws"
    ws.mkdir()

    # Fake pinned 0.47.1 installation so test runs everywhere without needing host artifacts.
    node_modules = tmp_path / "native" / "node_modules" / "@aikdna"
    cli_src = node_modules / "kdna-cli" / "src"
    cli_src.mkdir(parents=True)
    (cli_src / "cli.js").write_text("process.exit(2);\n", encoding="utf-8")
    (node_modules / "kdna-cli" / "package.json").write_text(
        json.dumps({"name": kdna_native.CLI_PACKAGE, "version": kdna_native.CLI_VERSION}),
        encoding="utf-8",
    )
    (node_modules / "kdna-core").mkdir(parents=True)
    (node_modules / "kdna-core" / "package.json").write_text(
        json.dumps({"name": kdna_native.CORE_PACKAGE, "version": kdna_native.CORE_VERSION}),
        encoding="utf-8",
    )
    (node_modules / "kdna-read").mkdir(parents=True)
    (node_modules / "kdna-read" / "package.json").write_text(
        json.dumps({"name": kdna_native.READ_PACKAGE, "version": kdna_native.READ_VERSION}),
        encoding="utf-8",
    )
    (node_modules / "kdna-cli" / "public-contract-binding.json").write_text(
        json.dumps(
            {
                "implementation": {"name": kdna_native.CLI_PACKAGE, "version": kdna_native.CLI_VERSION},
                "tuple": {
                    "container": kdna_native.REQUIRED_CONTAINER_VERSION,
                    "read": kdna_native.REQUIRED_READ_CONTRACT,
                },
                "accepted_core": {"name": kdna_native.CORE_PACKAGE, "version": kdna_native.CORE_VERSION},
                "accepted_read": {"name": kdna_native.READ_PACKAGE, "version": kdna_native.READ_VERSION},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(kdna_native.ENV_CLI_JS, str(cli_src / "cli.js"))

    tools = {t.__name__: t for t in kdna_tools_mod.kdna_tools(workspace=str(ws))}

    # Retired studio tools must not exist.
    assert "kdna_studio_create" not in tools
    assert "kdna_studio_export" not in tools
    assert "kdna_create" in tools and "kdna_revise" in tools
    assert "kdna_diff" in tools and "kdna_review" in tools

    # kdna_unpack on 0.47.1 -> structured unsupported error (no crash, clear alternatives).
    unpack_res = tools["kdna_unpack"](str(ws / "demo.kdna"), str(ws / "out"))
    assert unpack_res["ok"] is False
    assert unpack_res["error"] == "KDNA_UNPACK_UNSUPPORTED"
    assert unpack_res["code"] == "KDNA_COMMAND_UNAVAILABLE"
    assert "alternatives" in unpack_res and "kdna_inspect" in unpack_res["alternatives"]

    # kdna_unpack with NUL byte -> structured KDNA_PATH_INVALID (never raises ValueError).
    nul_unpack = tools["kdna_unpack"]("bad\x00.kdna", str(ws / "out"))
    assert nul_unpack["ok"] is False
    assert nul_unpack["error"] == "KDNA_PATH_INVALID"

    # kdna_create enforces workspace containment, NUL safety, and strict asset_type enum.
    r_out_escape = tools["kdna_create"](
        asset_id="safe-domain",
        title="Safe",
        judgments=[{"id": "j:1", "focus": "F", "statement": "S", "applies_when": "A"}],
        out="../outside.kdna",
    )
    assert r_out_escape["ok"] is False and r_out_escape["error"] == "KDNA_PATH_OUTSIDE_WORKSPACE"
    r_out_nul = tools["kdna_create"](
        asset_id="safe-domain",
        title="Safe",
        judgments=[{"id": "j:1", "focus": "F", "statement": "S", "applies_when": "A"}],
        out="bad\x00.kdna",
    )
    assert r_out_nul["ok"] is False and r_out_nul["error"] == "KDNA_PATH_INVALID"
    r_bad_type = tools["kdna_create"](
        asset_id="safe-domain",
        title="Safe",
        asset_type="soul",
        judgments=[{"id": "j:1", "focus": "F", "statement": "S", "applies_when": "A"}],
    )
    assert r_bad_type["ok"] is False and r_bad_type["error"] == "KDNA_AUTHORING_ASSET_TYPE_INVALID"


def test_kdna_routes_return_400_on_nul_and_enforce_write_chmod_containment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E4-P2-1: NUL/invalid paths return HTTP 400 (never 500); write/chmod routes enforce containment."""
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o755)
    os.chmod(outside, 0o755)
    outside_mode_before = stat.S_IMODE(outside.stat().st_mode)

    sym_escape = ws / "sym-out"
    sym_escape.symlink_to(outside)

    manager = _manager(tmp_path, monkeypatch, workspace=ws, provider=_StubProvider())
    client = TestClient(create_app(manager))

    # 1. NUL bytes on every path-accepting KDNA endpoint return HTTP 400 (never 500).
    for endpoint, payload in (
        ("/v1/kdna/inspect", {"asset": "bad\x00.kdna"}),
        ("/v1/kdna/lineage", {"asset": "bad\x00.kdna"}),
        ("/v1/kdna/validate", {"asset": "bad\x00.kdna"}),
        ("/v1/kdna/plan-load", {"asset": "bad\x00.kdna"}),
        ("/v1/kdna/load", {"asset": "bad\x00.kdna"}),
        ("/v1/kdna/activate", {"asset": "bad\x00.kdna", "confirmed": True}),
        ("/v1/kdna/deactivate", {"asset": "bad\x00.kdna"}),
        ("/v1/kdna/activation/state", {"asset": "bad\x00.kdna", "state": "disabled"}),
        ("/v1/kdna/create", {"asset_id": "kdna:demo:a", "title": "T", "axioms": ["A"], "out": "bad\x00.kdna"}),
        ("/v1/kdna/mcp/host-dir", {"base": "bad\x00dir"}),
    ):
        resp = client.post(endpoint, json=payload)
        assert resp.status_code == 400, (endpoint, resp.status_code, resp.text)
        assert resp.json().get("ok") is False

    # 2. POST /v1/kdna/create rejects traversal, absolute outside path, and symlink escape.
    for bad_out in ("../escape.kdna", str(outside / "escape.kdna"), "sym-out/escape.kdna"):
        resp = client.post(
            "/v1/kdna/create",
            json={"asset_id": "kdna:demo:escape", "title": "Escape", "axioms": ["A"], "out": bad_out},
        )
        assert resp.status_code == 400, (bad_out, resp.status_code, resp.text)
        assert resp.json().get("ok") is False
    assert list(outside.iterdir()) == []

    # 3. POST /v1/kdna/mcp/host-dir rejects external/traversal/symlink dirs without mkdir or chmod!
    for bad_base in (str(outside), "../outside", str(ws / "sym-out"), str(ws / "sym-out" / "nested")):
        resp = client.post("/v1/kdna/mcp/host-dir", json={"base": bad_base})
        assert resp.status_code == 400, (bad_base, resp.status_code, resp.text)
        assert resp.json().get("ok") is False
    assert stat.S_IMODE(outside.stat().st_mode) == outside_mode_before
    assert not (outside / "nested").exists()

    # 4. Round-2 E4-P2: `nonexistent/../<sym_inner>` MUST NOT bypass same-workspace zero-symlink check,
    #    and `/v1/kdna/mcp/host-dir` occupied by a regular file MUST return HTTP 400 (never 500).
    real_inner = ws / "real-inner"
    real_inner.mkdir()
    sym_inner = ws / "sym-inner"
    sym_inner.symlink_to(real_inner)

    for tricky_out in (
        "nonexistent/../sym-inner/evil.kdna",
        "nonexistent/sub/../../sym-inner/evil.kdna",
        "nonexistent/../sym-inner/../clean.kdna",
    ):
        resp = client.post(
            "/v1/kdna/create",
            json={"asset_id": "kdna:demo:sym", "title": "Sym", "axioms": ["A"], "out": tricky_out},
        )
        assert resp.status_code == 400, (tricky_out, resp.status_code, resp.text)
        assert resp.json().get("error") == "KDNA_PATH_SYMLINK_FORBIDDEN"

    for tricky_base in (
        "nonexistent/../sym-inner",
        "nonexistent/../sym-inner/nested",
        "nonexistent/../sym-inner/../other",
    ):
        resp = client.post("/v1/kdna/mcp/host-dir", json={"base": tricky_base})
        assert resp.status_code == 400, (tricky_base, resp.status_code, resp.text)
        assert resp.json().get("error") == "KDNA_PATH_SYMLINK_FORBIDDEN"

    occupied_file = ws / "occupied-file.txt"
    occupied_file.write_text("plain file", encoding="utf-8")
    for file_base in ("occupied-file.txt", "occupied-file.txt/nested"):
        resp = client.post("/v1/kdna/mcp/host-dir", json={"base": file_base})
        assert resp.status_code == 400, (file_base, resp.status_code, resp.text)
        assert resp.json().get("ok") is False
        assert resp.json().get("error") == "KDNA_PATH_NOT_A_DIRECTORY"
    assert occupied_file.read_text(encoding="utf-8") == "plain file"

    # 5. Valid contained requests still work cleanly (200).
    ok_default = client.post("/v1/kdna/mcp/host-dir", json={})
    assert ok_default.status_code == 200
    assert Path(ok_default.json()["host_dir"]).is_dir()

    ok_ws_sub = client.post("/v1/kdna/mcp/host-dir", json={"base": "kdna-host-sub"})
    assert ok_ws_sub.status_code == 200
    assert Path(ok_ws_sub.json()["host_dir"]).resolve() == (ws / "kdna-host-sub").resolve()
