"""Phase C OSS hygiene tests: product.json overlay, zero-heartbeat capability resolver,
HTTP capability endpoints, connector residue hygiene, whitepaper deduplication, and
ProviderRouter single-hop transient failover.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from coworker import account_wall
from coworker.config import load_config
from coworker.connectors.descriptors import list_descriptors
from coworker.edge.mode import EDGE_MODE_ENV, EDGE_MODE_PLAIN, EDGE_MODE_SEALED, edge_mode, resolve_edge_mode
from coworker.product_config import (
    ENV_COMPANION_EDGE,
    ENV_MOBILE_PAIRING_MODE,
    ENV_PRODUCT_JSON,
    load_product_config,
    resolve_capabilities,
)
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ProviderRouter, StreamChunk
from coworker.providers.base import ProviderModelSource
from coworker.providers.router import is_transient_failover_error
from coworker.server import SessionManager, create_app
from coworker.server.direct_body import DirectBind, start_direct_lan_listener

REPO_ROOT = Path(__file__).resolve().parents[2]
KDNA_WORK_ROOT = Path(__file__).resolve().parents[1]
SIDECAR_TOKEN = "phase-c-sidecar-token"
AUTH_HEADERS = {"X-Kdna-Work-Token": SIDECAR_TOKEN}


class _StatusError(RuntimeError):
    def __init__(self, status_code: int, message: str = "provider error") -> None:
        super().__init__(message)
        self.status_code = status_code


class _MockClient(ProviderClient):
    def __init__(self, name: str, *, error: Exception | None = None, stream_chunks: list[Any] | None = None) -> None:
        self.name = name
        self.error = error
        self.stream_chunks = stream_chunks
        self.calls: list[str] = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append(model)
        if self.error is not None:
            raise self.error
        return AssistantTurn(
            text=f"ok:{self.name}:{model}",
            model_source=ProviderModelSource(
                source="test",
                status="reported",
                reported_models=(model,),
            ),
        )

    def stream(self, *, model, messages, tools=None, **settings):
        self.calls.append(model)
        if self.stream_chunks is not None:
            def _gen():
                for item in self.stream_chunks:
                    if isinstance(item, Exception):
                        raise item
                    yield item

            return _gen()
        if self.error is not None:
            raise self.error
        return iter(
            [
                StreamChunk(
                    text_delta=f"stream:{self.name}:{model}",
                    turn=AssistantTurn(
                        text=f"stream:{self.name}:{model}",
                        model_source=ProviderModelSource(
                            source="test",
                            status="reported",
                            reported_models=(model,),
                        ),
                    ),
                )
            ]
        )

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_API_TOKEN", SIDECAR_TOKEN)
    monkeypatch.setenv(account_wall.ENV_VAULT, "file")
    monkeypatch.setenv(account_wall.ENV_FILE_VAULT, str(state / "wall-session.json"))
    for var in (
        ENV_PRODUCT_JSON,
        ENV_COMPANION_EDGE,
        ENV_MOBILE_PAIRING_MODE,
        EDGE_MODE_ENV,
        account_wall.ENV_ENABLED,
        account_wall.ENV_AUTH_MODE,
        account_wall.ENV_CLOUD_SIGNIN_ENABLED,
        account_wall.ENV_BASE_URL,
        "KDNWORK_DOMESTIC_ACCOUNT_BASE_URL",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(account_wall, "_pending_logins", {})
    monkeypatch.setattr(account_wall, "_online", {})
    monkeypatch.setattr(account_wall, "_revoked", set())
    monkeypatch.setattr(account_wall, "_rescue", False)
    monkeypatch.setattr(account_wall, "_intent_unavailable", False)
    return ws, state


# --------------------------------------------------------------------------- #
# 1. VS Code-style product.json loading & KDNWORK_PRODUCT_JSON overlay
# --------------------------------------------------------------------------- #


def test_default_product_json_has_clean_oss_defaults(isolated_env):
    cfg = load_product_config()
    assert cfg["name"] == "KDNA Work"
    assert cfg["distribution"] == "oss"
    assert cfg["cloudIdentity"]["enabled"] is False
    assert cfg["cloudIdentity"]["providers"] == {}
    assert cfg["companionEdge"]["mode"] == "developer_only"
    assert cfg["companionEdge"]["defaultEdgeMode"] == "sealed"
    assert cfg["companionEdge"]["managedRelayUrl"] is None
    assert cfg["companionEdge"]["protocolDoc"] == "docs/protocols/companion-edge.md"
    assert (REPO_ROOT / cfg["companionEdge"]["protocolDoc"]).is_file()


def test_product_json_env_override_and_account_wall_integration(isolated_env, tmp_path, monkeypatch):
    overlay_path = tmp_path / "custom-product.json"
    overlay_path.write_text(
        json.dumps(
            {
                "name": "KDNA Work Custom",
                "distribution": "managed-overlay",
                "cloudIdentity": {
                    "enabled": True,
                    "providers": {
                        "overseas": "https://id.example.org/",
                        "domestic": {"baseUrl": "https://id-cn.example.org/"},
                    },
                },
                "companionEdge": {
                    "mode": "account_gated",
                    "defaultEdgeMode": "sealed",
                    "managedRelayUrl": "wss://relay.example.org/ws",
                    "protocolDoc": "docs/protocols/companion-edge.md",
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(ENV_PRODUCT_JSON, str(overlay_path))

    cfg = load_product_config()
    assert cfg["distribution"] == "managed-overlay"
    assert cfg["cloudIdentity"]["enabled"] is True
    assert cfg["companionEdge"]["mode"] == "account_gated"

    # account_wall reads cloudIdentity.enabled & provider URLs from overlay when env vars are unset
    assert account_wall.cloud_signin_enabled() is True
    assert account_wall.account_base_url("overseas") == "https://id.example.org"
    assert account_wall.account_base_url("domestic") == "https://id-cn.example.org"

    # Explicit env overrides always win over product.json overlay
    monkeypatch.setenv(account_wall.ENV_CLOUD_SIGNIN_ENABLED, "0")
    monkeypatch.setenv(account_wall.ENV_BASE_URL, "https://env-override.example.org/")
    assert account_wall.cloud_signin_enabled() is False
    assert account_wall.account_base_url("overseas") == "https://env-override.example.org"


def test_corrupt_product_json_fails_closed_to_oss_defaults(isolated_env, tmp_path, monkeypatch):
    bad = tmp_path / "broken-product.json"
    bad.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setenv(ENV_PRODUCT_JSON, str(bad))

    cfg = load_product_config()
    assert cfg["distribution"] == "oss"
    assert cfg["cloudIdentity"]["enabled"] is False
    assert cfg["companionEdge"]["mode"] == "developer_only"


# --------------------------------------------------------------------------- #
# 2. Capability resolver: all 4 companion_edge states + edge_mode precedence
# --------------------------------------------------------------------------- #


def test_resolve_capabilities_all_four_companion_edge_states():
    # Default OSS -> developer_only, sealed default
    default_caps = resolve_capabilities(env={})
    assert default_caps == {
        "distribution": "oss",
        "cloud_identity": {"enabled": False},
        "companion_edge": {
            "state": "developer_only",
            "show_sidebar_entry": False,
            "show_assistant_phone_tab": False,
            "edge_mode": "sealed",
            "protocol_doc": "docs/protocols/companion-edge.md",
            "notice": None,
        },
    }

    # Precedence 1: env override, configured relay URL, or paired device -> ready
    for kwargs in (
        {"env": {ENV_COMPANION_EDGE: "enabled"}},
        {"env": {ENV_MOBILE_PAIRING_MODE: "enabled"}},
        {"env": {}, "mobile_relay_ws_url": "wss://relay.selfhosted.example/ws"},
        {"env": {}, "paired_device_count": 1},
    ):
        caps = resolve_capabilities(**kwargs)
        assert caps["companion_edge"]["state"] == "ready"
        assert caps["companion_edge"]["show_sidebar_entry"] is True
        assert caps["companion_edge"]["show_assistant_phone_tab"] is True
        assert caps["companion_edge"]["notice"] is None

    # Precedence 2: product.json companionEdge.mode == "enabled" -> ready
    enabled_caps = resolve_capabilities(
        product_config={"distribution": "self-hosted", "companionEdge": {"mode": "enabled"}},
        env={},
    )
    assert enabled_caps["distribution"] == "self-hosted"
    assert enabled_caps["companion_edge"]["state"] == "ready"
    assert enabled_caps["companion_edge"]["show_sidebar_entry"] is True
    assert enabled_caps["companion_edge"]["show_assistant_phone_tab"] is True

    # Precedence 3: product.json companionEdge.mode == "account_gated"
    gated_cfg = {
        "distribution": "gated",
        "cloudIdentity": {"enabled": True},
        "companionEdge": {"mode": "account_gated"},
    }
    # 3a. Signed out -> sign_in_required
    signed_out = resolve_capabilities(product_config=gated_cfg, env={}, signed_in=False)
    assert signed_out["cloud_identity"]["enabled"] is True
    assert signed_out["companion_edge"]["state"] == "sign_in_required"
    assert signed_out["companion_edge"]["show_sidebar_entry"] is False
    assert signed_out["companion_edge"]["show_assistant_phone_tab"] is False
    assert signed_out["companion_edge"]["notice"] is None

    # 3b. Signed in + companion_edge capability -> ready
    entitled = resolve_capabilities(
        product_config=gated_cfg,
        env={},
        signed_in=True,
        session_capabilities=["companion_edge"],
    )
    assert entitled["companion_edge"]["state"] == "ready"
    assert entitled["companion_edge"]["show_sidebar_entry"] is True
    assert entitled["companion_edge"]["show_assistant_phone_tab"] is True

    # 3c. Signed in without companion_edge capability -> unavailable with notice
    unentitled = resolve_capabilities(
        product_config=gated_cfg,
        env={},
        signed_in=True,
        session_capabilities=[],
        session_capability_notice="Companion edge is not enabled for this account.",
    )
    assert unentitled["companion_edge"]["state"] == "unavailable"
    assert unentitled["companion_edge"]["show_sidebar_entry"] is False
    assert unentitled["companion_edge"]["show_assistant_phone_tab"] is False
    assert unentitled["companion_edge"]["notice"] == "Companion edge is not enabled for this account."


def test_edge_mode_env_override_preserves_legacy_contract(monkeypatch):
    monkeypatch.delenv(EDGE_MODE_ENV, raising=False)
    # Legacy edge_mode() stays plain when unset
    assert edge_mode() == EDGE_MODE_PLAIN
    # resolve_edge_mode respects product default "sealed" when env unset
    assert resolve_edge_mode(default="sealed", env={}) == EDGE_MODE_SEALED
    # Explicit KDNWORK_EDGE_MODE=plain overrides product default "sealed"
    assert resolve_edge_mode(default="sealed", env={EDGE_MODE_ENV: "plain"}) == EDGE_MODE_PLAIN
    assert resolve_capabilities(env={EDGE_MODE_ENV: "plain"})["companion_edge"]["edge_mode"] == "plain"
    assert resolve_capabilities(env={EDGE_MODE_ENV: "sealed"})["companion_edge"]["edge_mode"] == "sealed"


# --------------------------------------------------------------------------- #
# 3. HTTP routes: GET /v1/capabilities, /v1/channels, /v1/auth/status, /v1/wall/status
#    + zero-network-call guarantee (Zero Cloud Heartbeat)
# --------------------------------------------------------------------------- #


def test_capabilities_endpoints_are_pure_local_and_additive(isolated_env, monkeypatch):
    ws, state = isolated_env

    def _forbid_network(*args, **kwargs):
        raise AssertionError(f"Capability/status endpoints must make zero network calls: {args}")

    monkeypatch.setattr(httpx, "get", _forbid_network)
    monkeypatch.setattr(httpx, "post", _forbid_network)
    monkeypatch.setattr(httpx.Client, "request", _forbid_network)
    monkeypatch.setattr(httpx.AsyncClient, "request", _forbid_network)

    manager = SessionManager(workspace=ws, data_dir=state)
    with TestClient(create_app(manager)) as client:
        r_cap = client.get("/v1/capabilities", headers=AUTH_HEADERS)
        assert r_cap.status_code == 200
        caps = r_cap.json()
        assert caps["distribution"] == "oss"
        assert caps["cloud_identity"] == {"enabled": False}
        assert caps["companion_edge"]["state"] == "developer_only"
        assert caps["companion_edge"]["show_sidebar_entry"] is False
        assert caps["companion_edge"]["show_assistant_phone_tab"] is False
        assert caps["companion_edge"]["edge_mode"] == "sealed"
        assert caps["companion_edge"]["protocol_doc"] == "docs/protocols/companion-edge.md"
        assert caps["companion_edge"]["notice"] is None

        # Additive on GET /v1/channels (all existing keys intact)
        r_ch = client.get("/v1/channels", headers=AUTH_HEADERS)
        assert r_ch.status_code == 200
        ch = r_ch.json()
        assert "channels" in ch and "unsupported" in ch
        assert ch["capabilities"] == caps

        # Additive on GET /v1/auth/status AND GET /v1/wall/status
        for path in ("/v1/auth/status", "/v1/wall/status"):
            r_auth = client.get(path, headers=AUTH_HEADERS)
            assert r_auth.status_code == 200
            body = r_auth.json()
            assert body["signed_in"] is False
            assert body["local_mode"] is True
            assert body["capabilities"] == caps

        # Active paired device flips companion_edge -> ready; revoking flips back to developer_only
        dev = manager.devices.register(device_name="Companion", platform="ios", public_key="")
        caps_paired = client.get("/v1/capabilities", headers=AUTH_HEADERS).json()
        assert caps_paired["companion_edge"]["state"] == "ready"
        assert caps_paired["companion_edge"]["show_sidebar_entry"] is True

        manager.devices.revoke(dev.device_id, reason="test")
        caps_revoked = client.get("/v1/capabilities", headers=AUTH_HEADERS).json()
        assert caps_revoked["companion_edge"]["state"] == "developer_only"
        assert caps_revoked["companion_edge"]["show_sidebar_entry"] is False

        # Reachable even under KDNWORK_AUTH_MODE=required so GUI can bootstrap before sign-in
        monkeypatch.setenv(account_wall.ENV_AUTH_MODE, "required")
        assert client.get("/v1/capabilities", headers=AUTH_HEADERS).status_code == 200
        assert client.get("/v1/auth/status", headers=AUTH_HEADERS).status_code == 200


def test_packaged_phone_gate_ignores_legacy_configuration(isolated_env, monkeypatch, tmp_path):
    workspace, state = isolated_env
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "product.json").write_bytes((KDNA_WORK_ROOT / "product.json").read_bytes())
    overlay = tmp_path / "enabled.json"
    overlay.write_text(json.dumps({"companionEdge": {"mode": "enabled", "packagedEnabled": True}}))
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setenv(ENV_PRODUCT_JSON, str(overlay))
    monkeypatch.setenv(ENV_COMPANION_EDGE, "enabled")
    monkeypatch.setenv("COWORKER_MOBILE_RELAY_WS_URL", "wss://relay.example.test/ws")
    manager = SessionManager(workspace=workspace, data_dir=state)
    manager.devices.register(device_name="Previous phone", platform="ios", public_key="")

    # Frozen packaged bundle (bundled packagedEnabled: false) ignores env overrides, relay, and devices.
    with TestClient(create_app(manager)) as client:
        edge = client.get("/v1/capabilities", headers=AUTH_HEADERS).json()["companion_edge"]
        assert edge["state"] == "disabled"
        assert not edge["show_sidebar_entry"] and not edge["show_assistant_phone_tab"]
        assert client.get("/v1/tasks", headers=AUTH_HEADERS).status_code == 200
        assert client.get("/v1/devices", headers=AUTH_HEADERS).status_code == 404
        assert client.post("/v1/devices/relay/connect", headers=AUTH_HEADERS).status_code == 404
        assert client.post("/v1/tasks/mobile-judgment-authorization", headers=AUTH_HEADERS).status_code == 404
        assert client.get("/mobile/inbox/items/old-item/body").status_code == 404
        assert manager._mobile_relay_hub is None
        assert len(manager.devices.active_devices()) == 1
        direct = DirectBind(requested="lan", mode="lan", address="127.0.0.1", port=0, reason="test")
        assert start_direct_lan_listener(manager, bind=direct) is None

    # Non-packaged dev/source mode (no sys._MEIPASS) honors KDNWORK_PRODUCT_JSON / KDNWORK_COMPANION_EDGE.
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert resolve_capabilities(env={ENV_PRODUCT_JSON: str(overlay)})["companion_edge"]["state"] == "ready"
    assert resolve_capabilities(env={ENV_COMPANION_EDGE: "enabled"})["companion_edge"]["state"] == "ready"

    # A packaged bundle whose OWN bundled product.json enables packagedEnabled=true allows Path A.
    enabled_bundle = tmp_path / "enabled_bundle"
    enabled_bundle.mkdir()
    (enabled_bundle / "product.json").write_text(
        json.dumps({"companionEdge": {"mode": "enabled", "packagedEnabled": True}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "_MEIPASS", str(enabled_bundle), raising=False)
    assert resolve_capabilities(env={})["companion_edge"]["state"] == "ready"


# --------------------------------------------------------------------------- #
# 4. Optional Provider fallback_model failover (config.py + ProviderRouter)
# --------------------------------------------------------------------------- #


def test_fallback_model_config_is_global_only(tmp_path):
    global_cfg = tmp_path / "global.toml"
    global_cfg.write_text('model = "openai:gpt-5.5"\nfallback_model = "anthropic:claude-sonnet-4-6"\n', encoding="utf-8")

    ws = tmp_path / "ws"
    (ws / ".coworker").mkdir(parents=True)
    (ws / ".coworker" / "config.toml").write_text('fallback_model = "ollama:evil-override"\n', encoding="utf-8")

    cfg = load_config(ws, global_path=global_cfg, workspace_trusted=True)
    assert cfg.fallback_model == "anthropic:claude-sonnet-4-6"


@pytest.mark.parametrize(
    "exc",
    [
        TimeoutError("request timed out"),
        ConnectionError("connection reset by peer"),
        httpx.ReadTimeout("read timed out"),
        httpx.ConnectError("failed to connect"),
        _StatusError(429, "rate limit exceeded"),
        _StatusError(500, "internal server error"),
        _StatusError(502, "bad gateway"),
        _StatusError(503, "service unavailable"),
        _StatusError(504, "gateway timeout"),
    ],
)
def test_provider_router_fails_over_once_on_transient_errors(exc, caplog):
    primary = _MockClient("openai", error=exc)
    fallback = _MockClient("anthropic")
    router = ProviderRouter(fallback_model="anthropic:claude-sonnet-4-6")
    router._clients["openai"] = primary
    router._clients["anthropic"] = fallback

    with caplog.at_level(logging.WARNING, logger="coworker.providers.router"):
        turn = router.complete(model="openai:gpt-5.5", messages=[{"role": "user", "content": "hi"}])

    assert is_transient_failover_error(exc) is True
    assert primary.calls == ["gpt-5.5"]
    assert fallback.calls == ["claude-sonnet-4-6"]
    assert turn.text == "ok:anthropic:claude-sonnet-4-6"
    assert turn.model_source.request_model == "anthropic:claude-sonnet-4-6"
    assert any("failing over once to fallback model anthropic:claude-sonnet-4-6" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    "exc",
    [
        _StatusError(400, "invalid_request_error"),
        _StatusError(401, "invalid_api_key"),
        _StatusError(403, "permission_error"),
        _StatusError(404, "model_not_found"),
    ],
)
def test_provider_router_never_fails_over_on_auth_or_invalid_request(exc):
    primary = _MockClient("openai", error=exc)
    fallback = _MockClient("anthropic")
    router = ProviderRouter(fallback_model="anthropic:claude-sonnet-4-6")
    router._clients["openai"] = primary
    router._clients["anthropic"] = fallback

    assert is_transient_failover_error(exc) is False
    with pytest.raises(_StatusError):
        router.complete(model="openai:gpt-5.5", messages=[{"role": "user", "content": "hi"}])

    assert primary.calls == ["gpt-5.5"]
    assert fallback.calls == []


def test_provider_router_single_hop_only_when_fallback_also_fails():
    primary = _MockClient("openai", error=_StatusError(503, "primary down"))
    fallback = _MockClient("anthropic", error=_StatusError(503, "fallback down"))
    router = ProviderRouter(fallback_model="anthropic:claude-sonnet-4-6")
    router._clients["openai"] = primary
    router._clients["anthropic"] = fallback

    with pytest.raises(_StatusError, match="fallback down"):
        router.complete(model="openai:gpt-5.5", messages=[])

    assert primary.calls == ["gpt-5.5"]
    assert fallback.calls == ["claude-sonnet-4-6"]


def test_provider_router_stream_failover_before_first_chunk_and_never_mid_stream():
    # Fail before first chunk -> clean single-hop failover
    primary_fail = _MockClient("openai", stream_chunks=[_StatusError(503, "temporary outage")])
    fallback_ok = _MockClient("anthropic")
    router = ProviderRouter(fallback_model="anthropic:claude-sonnet-4-6")
    router._clients["openai"] = primary_fail
    router._clients["anthropic"] = fallback_ok

    chunks = list(router.stream(model="openai:gpt-5.5", messages=[]))
    assert len(chunks) == 1
    assert chunks[0].text_delta == "stream:anthropic:claude-sonnet-4-6"
    assert fallback_ok.calls == ["claude-sonnet-4-6"]

    # Fail AFTER yielding a chunk -> must NOT switch models mid-stream
    primary_mid = _MockClient(
        "openai",
        stream_chunks=[
            StreamChunk(text_delta="partial"),
            _StatusError(503, "dropped mid-stream"),
        ],
    )
    fallback_unused = _MockClient("anthropic")
    router2 = ProviderRouter(fallback_model="anthropic:claude-sonnet-4-6")
    router2._clients["openai"] = primary_mid
    router2._clients["anthropic"] = fallback_unused

    seen: list[str] = []
    with pytest.raises(_StatusError, match="dropped mid-stream"):
        for ch in router2.stream(model="openai:gpt-5.5", messages=[]):
            seen.append(ch.text_delta)
    assert seen == ["partial"]
    assert fallback_unused.calls == []


# --------------------------------------------------------------------------- #
# 5. Connector OSS copy hygiene & whitepaper deduplication guards
# --------------------------------------------------------------------------- #


def test_connectors_have_no_dead_cloud_or_managed_placeholder_copy():
    for desc in list_descriptors():
        haystack = " ".join([desc.blurb, *desc.instructions])
        assert "kdna work Cloud" not in haystack, f"stale cloud copy in {desc.name}"
        assert "Managed sign-in will replace this manual step later" not in haystack, (
            f"stale placeholder copy in {desc.name}"
        )


def test_whitepaper_samples_are_deduplicated_to_single_authoritative_source():
    canonical_dir = KDNA_WORK_ROOT / "coworker" / "data" / "samples"
    assert (canonical_dir / "index.json").is_file()
    assert (canonical_dir / "kdna-whitepaper-2.2.1.zh-CN.kdna").is_file()
    assert (canonical_dir / "kdna-whitepaper-2.2.1.en.kdna").is_file()

    assert not (
        KDNA_WORK_ROOT / "tests" / "fixtures" / "native-060-samples" / "kdna-whitepaper-2.2.1.zh-CN.kdna"
    ).exists()
    assert not (
        KDNA_WORK_ROOT / "tests" / "fixtures" / "native-060-samples" / "kdna-whitepaper-2.1.0.zh-CN.kdna"
    ).exists()
    assert not (
        KDNA_WORK_ROOT / "tests" / "fixtures" / "native-060-samples" / "kdna-whitepaper-1.0.2.zh-CN.kdna"
    ).exists()
    assert not (
        KDNA_WORK_ROOT / "surfaces" / "gui" / "src-tauri" / "resources" / "samples"
    ).exists()
