"""G4 ② — the growth switch gets a door that is not a terminal（A 限幅版）.

`[growth]` had a CLI handle (`growth enable|disable`) and a read endpoint (`GET /v1/growth`), but no
route wrote it — so the GUI could not flip it（能力在、路径缺）. This unit adds **exactly one
boolean**: `enabled`.

**刻意不在这条路由上**：`every_n_turns` 与 `model`。它们直接决定"花会话自己预算的后台模型调用"，
属 **待 Owner 裁的 O-4**；传进来一律 **400，不忽略**（忽略等于让调用方以为改了）。

RED before this change, by observation: `POST /v1/growth` was a **404** and the GUI had nothing to
call (the CLI could still write it — that asymmetry is the point).
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from coworker.server import SessionManager, create_app


@pytest.fixture()
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(workspace=tmp_path)
    return TestClient(create_app(manager))


def test_the_switch_flips_on_disk_immediately_and_leaves_the_cadence_alone(client):
    from coworker.config import global_config_path, growth_settings, update_global_table

    # The user already chose a cadence on the CLI; the switch must not touch it.
    update_global_table("growth", {"every_n_turns": 7})
    before = growth_settings()
    assert "enabled" not in before and before["every_n_turns"] == 7

    res = client.post("/v1/growth", json={"enabled": True})

    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True and body["enabled"] is True
    assert body["config"] == str(global_config_path())
    after_on = growth_settings()
    assert after_on["enabled"] is True, "盘上立刻生效"
    assert after_on["every_n_turns"] == 7, "节拍没被动过"

    res = client.post("/v1/growth", json={"enabled": False})

    assert res.status_code == 200 and res.json()["enabled"] is False
    after_off = growth_settings()
    assert after_off["enabled"] is False and after_off["every_n_turns"] == 7


def test_the_default_is_untouched_when_nobody_calls_the_route(client):
    from coworker.config import global_config_path, growth_settings

    assert growth_settings() == {}, "默认仍是「没配置」（O-4 未裁前不动）"
    assert not global_config_path().exists(), "没有人调这条路由，就不会有这份配置"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"enabled": "yes"},
        {"enabled": 1},
        {"every_n_turns": 3},
        {"enabled": True, "every_n_turns": 3},
        {"enabled": False, "model": "light"},
    ],
)
def test_a_body_that_is_not_the_switch_is_refused_not_ignored(client, body):
    from coworker.config import global_config_path, growth_settings

    res = client.post("/v1/growth", json=body)

    assert res.status_code == 400, body
    assert res.json()["ok"] is False
    assert growth_settings() == {}, "拒绝就是拒绝：一个键都不写"
    assert not global_config_path().exists()
