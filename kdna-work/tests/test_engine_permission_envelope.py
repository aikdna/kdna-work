"""17l 第二步 / B15 —— 宿主侧引擎权限强制点的单元层判据。

端到端读数在 ``e2e-workspace/verify_engine_permission_enforcement.py``；这里把同一条判据拆成
可定位的断言：声明解析（fail closed）、具名目标、限量、宿主判类别（自报只收紧）、以及漏斗里
那一格**只能拒**。
"""

from __future__ import annotations

import json
from pathlib import Path

from coworker.tools import schema as ai
import pytest

from coworker.permissions import Mode, PermissionEngine
from coworker.satellites import permission_envelope as pe


def fixture() -> dict:
    return {
        "schema": pe.PERMISSION_SCHEMA,
        "defaultPolicy": "strictest",
        "classes": {
            "READ": {
                "allowed": True,
                "scope": ["host.context.get", "path:<projectDir>"],
                "limits": {"maxCallsPerRun": 4},
            },
            "EGRESS": {
                "allowed": True,
                "scope": [
                    "https://api.siliconflow.cn/v1/chat/completions",
                    "self-engine-loopback: http://127.0.0.1:3300-3399/api/",
                ],
                "limits": {"maxCallsPerRun": 8},
            },
            "WRITE_LOCAL": {
                "allowed": True,
                "scope": ["path:<outDir>"],
                "limits": {"maxCallsPerRun": 40},
            },
            "EXEC": {
                "allowed": True,
                "scope": ["host.engine.call", "proc:ffmpeg"],
                "limits": {"maxCallsPerRun": 12},
            },
            "EXTERNAL": {"allowed": False, "scope": [], "limits": {"maxCallsPerRun": 0}},
        },
    }


def parsed() -> pe.EnginePermissions:
    return pe.parse_engine_permissions(fixture(), engine_id="eng", manifest_path="<fixture>")


def test_well_formed_declaration_parses() -> None:
    permissions = parsed()
    assert permissions.ok is True
    assert sorted(permissions.classes) == sorted(pe.ENGINE_PERMISSION_CLASSES)


@pytest.mark.parametrize(
    "mutate, reason",
    [
        (lambda raw: raw["classes"].pop("EXEC"), "engine_permission_class_missing"),
        (
            lambda raw: raw["classes"].__setitem__(
                "READ", {"allowed": True, "scope": [], "limits": {"maxCallsPerRun": 1}}
            ),
            "engine_permission_allowed_with_empty_scope",
        ),
        (
            lambda raw: raw["classes"].__setitem__(
                "READ", {"allowed": True, "scope": ["*"], "limits": {"maxCallsPerRun": 1}}
            ),
            "engine_permission_scope_wildcard",
        ),
        (
            lambda raw: raw["classes"].__setitem__(
                "READ",
                {"allowed": True, "scope": ["example.cn"], "limits": {"maxCallsPerRun": 1}},
            ),
            "engine_permission_scope_bare_host",
        ),
        (
            lambda raw: raw["classes"].__setitem__(
                "READ",
                {"allowed": True, "scope": ["https://example.cn"], "limits": {"maxCallsPerRun": 1}},
            ),
            "engine_permission_scope_bare_origin",
        ),
        (
            lambda raw: raw["classes"].__setitem__(
                "EXEC", {"allowed": "yes", "scope": ["host.engine.call"], "limits": {}}
            ),
            "engine_permission_allowed_not_bool",
        ),
        (
            lambda raw: raw["classes"]["READ"].pop("limits"),
            "engine_permission_limits_not_object",
        ),
        (
            lambda raw: raw["classes"]["READ"].__setitem__("limits", {"maxCallsPerRun": "many"}),
            "engine_permission_limit_not_numeric",
        ),
        (
            lambda raw: raw.__setitem__("defaultPolicy", "permissive"),
            "engine_permissions_lax_default_policy",
        ),
        (lambda raw: raw.__setitem__("schema", "satellite.permissions@9"),
         "engine_permissions_unknown_schema"),
        (
            lambda raw: raw["classes"].__setitem__(
                "READ",
                {
                    "allowed": True,
                    "scope": ["file:///etc/passwd"],
                    "limits": {"maxCallsPerRun": 1},
                },
            ),
            "engine_permission_scope_forbidden_token",
        ),
    ],
)
def test_declaration_defects_fail_closed(mutate, reason: str) -> None:
    raw = fixture()
    mutate(raw)
    permissions = pe.parse_engine_permissions(raw, engine_id="eng")
    assert permissions.ok is False
    assert permissions.reason == reason


def test_missing_and_corrupt_manifest_fail_closed(tmp_path: Path) -> None:
    absent = pe.load_engine_permissions(tmp_path / "nope.json", engine_id="eng")
    assert absent.ok is False and absent.reason == "engine_permissions_missing"
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{ not json", encoding="utf-8")
    broken = pe.load_engine_permissions(corrupt, engine_id="eng")
    assert broken.ok is False and broken.reason == "engine_permissions_corrupt"
    no_block = tmp_path / "noblock.json"
    no_block.write_text(json.dumps({"app": {"id": "eng"}}), encoding="utf-8")
    empty = pe.load_engine_permissions(no_block, engine_id="eng")
    assert empty.ok is False and empty.reason == "engine_permissions_missing"


def test_named_targets_in_and_out_of_scope() -> None:
    permissions = parsed()
    assert pe.evaluate_engine_call(
        permissions, class_name="READ", target="path:/tmp/proj"
    ).allowed
    assert pe.evaluate_engine_call(
        permissions, class_name="EXEC", target="host.engine.call"
    ).allowed
    assert pe.evaluate_engine_call(
        permissions, class_name="EGRESS", target="http://127.0.0.1:3350/api/health"
    ).allowed
    out = pe.evaluate_engine_call(permissions, class_name="EXEC", target="proc:rm")
    assert out.allowed is False and out.reason == "engine_permission_target_out_of_scope"
    # 端口区间之外、以及区间外的 URL 都不算命中
    assert pe.target_matches_scope("http://127.0.0.1:3400/api/x",
                                   "self-engine-loopback: http://127.0.0.1:3300-3399/api/") is False
    assert pe.target_matches_scope("https://api.siliconflow.cn/v1/models",
                                   "https://api.siliconflow.cn/v1/chat/completions") is False


def test_limits_are_enforced_with_the_specific_ceiling() -> None:
    permissions = parsed()
    at_ceiling = pe.evaluate_engine_call(
        permissions, class_name="READ", target="path:/tmp/x", usage={"calls_this_run": 4}
    )
    assert at_ceiling.allowed is True
    over = pe.evaluate_engine_call(
        permissions, class_name="READ", target="path:/tmp/x", usage={"calls_this_run": 5}
    )
    assert over.allowed is False
    assert over.reason == "engine_permission_limit_exceeded"
    assert (over.limit, over.limit_value, over.observed) == ("maxCallsPerRun", 4.0, 5.0)


def test_external_class_disallowed_and_unknown_class() -> None:
    permissions = parsed()
    external = pe.evaluate_engine_call(
        permissions, class_name="EXTERNAL", target="https://x.example/a"
    )
    assert external.allowed is False
    assert external.reason == "engine_permission_class_disallowed"
    unknown = pe.evaluate_engine_call(permissions, class_name="NETWORK", target="x")
    assert unknown.reason == "engine_permission_unknown_class"


def test_request_target_must_be_named() -> None:
    permissions = parsed()
    for target in ("*", "https://*.example.cn/a", "path:/tmp/a b"):
        verdict = pe.evaluate_engine_call(permissions, class_name="READ", target=target)
        assert verdict.allowed is False
        assert verdict.reason == "engine_permission_target_malformed"
    absent = pe.evaluate_engine_call(permissions, class_name="READ", target="")
    assert absent.reason == "engine_permission_target_absent"


def test_per_run_ceiling_is_enforced_across_calls(tmp_path: Path) -> None:
    """台账把"每一次运行"的次数记下来，超了就是拒 —— 读数给出触发的那条限值。"""

    raw = fixture()
    raw["classes"]["READ"]["limits"] = {"maxCallsPerRun": 2}
    engine, ledger = build(tmp_path, raw)
    verdicts = [
        engine.evaluate(
            "mcp__eng__file_read", {"path": str(tmp_path / f"f{i}.md")},
            mcp_meta("eng", "file_read", "read"),
        )
        for i in range(3)
    ]
    assert [v.allowed for v in verdicts] == [True, True, False]
    assert verdicts[-1].engine_envelope == "engine_permission_limit_exceeded"
    assert "maxCallsPerRun=2" in verdicts[-1].reason
    assert ledger.calls("eng", "READ") == 2


def mcp_meta(engine_id: str, tool: str, effect: str) -> ai.ToolMetadata:
    return ai.ToolMetadata(
        name=f"mcp__{engine_id}__{tool}",
        category="mcp",
        risk_level="medium",
        requires_approval=False,
        metadata={"mcp_source": {"server": engine_id, "tool": tool}, "effect": effect},
    )


def build(tmp_path: Path, raw: dict, **kwargs) -> tuple[PermissionEngine, pe.EngineEnvelopeLedger]:
    manifest = tmp_path / "eng.app-manifest.json"
    manifest.write_text(
        json.dumps({"app": {"id": "eng"}, "permissions": raw}), encoding="utf-8"
    )
    registry = pe.EngineEnvelopeRegistry(manifests={"eng": str(manifest)})
    ledger = pe.EngineEnvelopeLedger()
    engine = PermissionEngine(
        tmp_path,
        mode=Mode.AUTO,
        engine_envelope=pe.make_engine_envelope_resolver(registry=registry, ledger=ledger),
        **kwargs,
    )
    return engine, ledger


def test_host_class_decides_not_the_engine(tmp_path: Path) -> None:
    """引擎自报 READ 很宽、却把 WRITE_LOCAL 关掉 —— 写盘这次调用仍然被拒。"""

    raw = fixture()
    raw["classes"]["READ"] = {
        "allowed": True,
        "scope": ["path:<projectDir>", "path:<outDir>", "host.engine.call"],
        "limits": {"maxCallsPerRun": 99},
    }
    raw["classes"]["WRITE_LOCAL"] = {
        "allowed": False, "scope": [], "limits": {"maxCallsPerRun": 0}
    }
    engine, _ledger = build(tmp_path, raw)
    write = engine.evaluate(
        "mcp__eng__file_write", {"path": str(tmp_path / "out.txt")},
        mcp_meta("eng", "file_write", "write_local"),
    )
    assert write.allowed is False
    assert write.engine_envelope == "engine_permission_class_disallowed"
    read = engine.evaluate(
        "mcp__eng__file_read", {"path": str(tmp_path / "in.txt")},
        mcp_meta("eng", "file_read", "read"),
    )
    assert read.allowed is True and read.engine_envelope == ""


def test_funnel_gate_is_terminal_and_only_refuses(tmp_path: Path) -> None:
    """漏斗里那一格：最宽容的审批阶梯替身也打不穿；它自己也不能把拒绝翻成放行。"""

    raw = fixture()
    raw["classes"]["EXEC"] = {
        "allowed": False, "scope": [], "limits": {"maxCallsPerRun": 0}
    }

    class AlwaysAllow:
        allowed = True
        reason = "allowlist: everything"
        rule = "anything -> anywhere"
        rung = "allowlist"

    engine, ledger = build(tmp_path, raw, approval_resolver=lambda *a, **k: AlwaysAllow())
    decision = engine.evaluate("mcp__eng__render", {}, mcp_meta("eng", "render", "exec"))
    assert decision.allowed is False
    assert decision.needs_user is False
    assert decision.engine_envelope == "engine_permission_class_disallowed"
    assert decision.rung == ""
    assert ledger.rows(), "every verdict is recorded"


def test_resolver_never_honours_an_allow(tmp_path: Path) -> None:
    """一个"永远放行"的 resolver 不会成为新的放行口 —— 判决与没有它时逐位相同。"""

    class RubberStamp:
        allowed = True
        reason = "looks fine"
        text = "looks fine"

    blessed = PermissionEngine(
        tmp_path, mode=Mode.INTERACTIVE, engine_envelope=lambda *a, **k: RubberStamp()
    )
    plain = PermissionEngine(tmp_path, mode=Mode.INTERACTIVE)
    for tool, args, effect in (
        ("file_read", {"path": str(tmp_path / "x")}, "read"),
        ("file_write", {"path": str(tmp_path / "y")}, "write_local"),
        ("render", {}, "exec"),
    ):
        meta = mcp_meta("eng", tool, effect)
        one = blessed.evaluate(f"mcp__eng__{tool}", args, meta)
        two = plain.evaluate(f"mcp__eng__{tool}", args, meta)
        assert (one.allowed, one.needs_user, one.reason) == (
            two.allowed, two.needs_user, two.reason
        ), tool


def test_non_engine_tools_are_untouched(tmp_path: Path) -> None:
    engine, _ledger = build(tmp_path, fixture())
    builtin = engine.evaluate("write_file", {"path": str(tmp_path / "x.txt")})
    assert builtin.allowed is True and builtin.engine_envelope == ""
    other = engine.evaluate(
        "mcp__gmail__send", {"to": "a@b.c"}, mcp_meta("gmail", "send", "external")
    )
    assert other.engine_envelope == ""


def test_envelope_status_reports_the_not_enforced_set(tmp_path: Path) -> None:
    manifest = tmp_path / "eng.app-manifest.json"
    manifest.write_text(
        json.dumps({"app": {"id": "eng"}, "permissions": fixture()}), encoding="utf-8"
    )
    registry = pe.EngineEnvelopeRegistry(manifests={"eng": str(manifest)})
    status = pe.envelope_status(registry)
    assert len(status) == 1
    assert status[0]["engineId"] == "eng"
    assert status[0]["envelopeOk"] is True
    assert status[0]["notEnforced"] == list(pe.NOT_ENFORCED)
