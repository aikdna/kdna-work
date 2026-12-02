#!/usr/bin/env python3
"""B8-A(17k) 端到端证据 —— **授权阶梯**：一次批准 → 常设规则 → 白名单。

判据（施工单原文）逐条落成**原始读数**：

1. **三级有确定语义**：``once`` 用完即消；``standing`` 绑**具名目标**且**带有效期或次数
   上限**；``allowlist`` 长期但仍可见可撤销。三级都在同一份读数里可枚举。
2. **升格显式**：谁、什么时候把 ``once`` 升成 ``standing``/``allowlist``、依据是什么，
   是**可回放的事件**（``LadderEvent`` 与 ``projects.models.MessageEvent`` 字段逐字相同，
   ``ladder_event_shape_matches_project_stream()`` 机器比对；``replay()`` 按 seq 重放并与
   现状对账）。
3. **撤销真生效**：撤销之后**下一次**同类动作**回到审批**（打的是同一条引擎调用，
   前后两个读数）。
4. **不许绕过**：``standing``/``allowlist`` 不能放宽 `risk.py` 的 ``exec`` /
   ``write_local``；施工单的 ``action_class="irreversible"`` 更是**连这一类都不进阶梯**。
   哪些类永不可升格 = ``approval.ladder.MAX_RUNG``（代码常量，判据可枚举）。
5. **可见**：``ladder_state()`` 一次读出"当前有哪些常设规则/白名单、谁批的、什么时候到期"，
   读数与事件流同源（``replay()['match']``）。

**负向对照（施工单指定的 5 条，逐条打真实模块）**：
① ``standing`` 绑到通配/裸域名 → 必红；② 撤销后仍放行 → 必红；③ 不可逆类被升格成
``allowlist`` → 必红；④ 升格事件缺失/乱序 → 必红；⑤ 过期后仍放行 → 必红。
另有**真文件注入**：把 ``approval/ladder.py`` 的对应判据逐个打坏 → 对应读数必须变红 →
**按字节还原** + sha256 前后值。

跑：``python e2e-workspace/verify_approval_ladder.py``；退出码 0 = 每一行 PASS。
它**不开端口、不读凭据、不碰 ``~/.kdnawork``**（状态全在 ``COWORKER_STATE_DIR`` 的临时目录）。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parent.parent
_OVERRIDE_ROOT = os.environ.get("KDNA_LADDER_OVERRIDE_ROOT")
if _OVERRIDE_ROOT:
    sys.path.insert(0, _OVERRIDE_ROOT)
else:
    sys.path.insert(0, str(_REPO / "kdna-work"))

_LADDER_PATH = _REPO / "kdna-work" / "coworker" / "approval" / "ladder.py"
_REPORT: list[dict[str, Any]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _REPORT.append({"ok": bool(ok), "name": name, "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  · {detail}" if detail else ""))


def _banner(text: str) -> None:
    print(f"\n{'─' * 72}\n{text}\n{'─' * 72}")


def _dump(label: str, payload: Any) -> None:
    print(f"· {label}: {json.dumps(payload, ensure_ascii=False, default=str)}")


# ── 漏斗里的那个"越权动作"：一个需要审批的连接器工具 ─────────────────────────
# 真连接器工具的类别来自**宿主配置的 metadata**（`mcp` + `effect=external`），不是名字。
# 所以这里造的是那个 metadata 形状本身——既有实现怎么判，这条链路就怎么判。
class _ConnectorMeta:
    category = "mcp"
    metadata = {"effect": "external"}
    requires_approval = True


_TOOL = "gmail_send_email"
_TARGET = "to:ops@example.test"


def _engine(ladder: Any = None, mode: Any = None):
    from coworker.approval import make_engine_resolver
    from coworker.permissions import Mode, PermissionEngine

    return PermissionEngine(
        Path(tempfile.mkdtemp(prefix="kdna-ladder-root-")),
        mode=mode or Mode.INTERACTIVE,
        approval_resolver=make_engine_resolver(ladder) if ladder is not None else None,
    )


def run_probe() -> dict[str, Any]:
    """确定性读数：每格一个原始事实。**跑在真模块上**（不是替身）。"""

    from coworker.approval import (
        LadderStore,
        Rung,
        check_binding,
        ladder_event_shape_matches_project_stream,
        make_engine_resolver,
        promotable_rungs,
        validate_promotion,
    )
    from coworker.risk import RiskClass, classify

    out: dict[str, Any] = {}

    def fresh() -> Any:
        return LadderStore(Path(tempfile.mkdtemp(prefix="kdna-ladder-")) / "ladder.json")

    out["event_shape_matches_project_stream"] = ladder_event_shape_matches_project_stream()
    out["promotable"] = {
        risk.value: list(promotable_rungs(risk)) for risk in RiskClass
    }
    out["tool_risk_with_metadata"] = classify(_TOOL, _ConnectorMeta()).value

    # ── ① 具名目标：通配 / 裸域名必红 ──
    out["binding"] = {
        target: check_binding(target).reason or "named"
        for target in (
            "*",
            "*.example.test",
            "https://*.example.test/x",
            "example.test",
            "api.example.test",
            "",
            "https://example.test/one",
            "to:ops@example.test",
        )
    }

    # ── ② 不可逆类：任何一级升格都必红 ──
    out["irreversible_promotions"] = {
        rung: getattr(
            validate_promotion(
                rung=rung,
                tool="run_shell",
                target="https://example.test/one",
                action_class="irreversible",
                approver="user",
                evidence="删除前先问",
            ),
            "reason",
            "allowed",
        )
        for rung in (Rung.STANDING, Rung.ALLOWLIST)
    }
    out["exec_promotions"] = {
        rung: getattr(
            validate_promotion(
                rung=rung,
                tool="run_shell",
                target="https://example.test/one",
                action_class="execute",
                approver="user",
                evidence="命令跑得勤",
            ),
            "reason",
            "allowed",
        )
        for rung in (Rung.STANDING, Rung.ALLOWLIST)
    }
    out["write_local_promotions"] = {
        rung: getattr(
            validate_promotion(
                rung=rung,
                tool="write_file",
                target="/tmp/example/out",
                risk="write_local",
                approver="user",
                evidence="老往这儿写",
            ),
            "reason",
            "allowed",
        )
        for rung in (Rung.STANDING, Rung.ALLOWLIST)
    }
    # 升格请求缺"谁批的 / 依据什么" → 必红。
    out["missing_attribution"] = {
        "no_approver": getattr(
            validate_promotion(
                rung=Rung.STANDING, tool=_TOOL, target=_TARGET,
                action_class="network", approver="", evidence="x",
            ),
            "reason",
            "allowed",
        ),
        "no_evidence": getattr(
            validate_promotion(
                rung=Rung.STANDING, tool=_TOOL, target=_TARGET,
                action_class="network", approver="user", evidence="",
            ),
            "reason",
            "allowed",
        ),
    }

    # ── ③ 正向链路：一次批准 → 常设规则 → 白名单（含撤销、命中、回到审批） ──
    store = fresh()
    engine_before = _engine()
    before = engine_before.evaluate(_TOOL, {"to": _TARGET}, _ConnectorMeta())
    out["before_any_rule"] = {
        "allowed": before.allowed, "needs_user": before.needs_user, "reason": before.reason
    }

    rule_id, once_event = store.record_once(
        tool=_TOOL, target=_TARGET, risk="external", approved_by="user",
        evidence="第一次给 ops@ 发信，人批了",
    )
    out["once"] = {"rule_id": rule_id, "event": once_event.to_dict()}

    standing = store.promote(
        rung=Rung.STANDING, tool=_TOOL, target=_TARGET, approved_by="user",
        evidence="一周内反复给同一个收件人发", rule_id=rule_id,
        risk="external", action_class="network",
        ttl_seconds=3600.0, max_uses=2,
    )
    out["standing"] = standing.to_dict()

    engine = _engine(store)
    first = engine.evaluate(_TOOL, {"to": _TARGET}, _ConnectorMeta())
    other = engine.evaluate(_TOOL, {"to": "to:someone-else@example.test"}, _ConnectorMeta())
    second = engine.evaluate(_TOOL, {"to": _TARGET}, _ConnectorMeta())
    third = engine.evaluate(_TOOL, {"to": _TARGET}, _ConnectorMeta())
    out["engine_after_standing"] = {
        "same_target_1": {"allowed": first.allowed, "rung": first.rung, "reason": first.reason},
        "other_target": {"allowed": other.allowed, "needs_user": other.needs_user},
        "same_target_2": {"allowed": second.allowed, "rung": second.rung},
        "same_target_3_after_max_uses": {
            "allowed": third.allowed, "needs_user": third.needs_user, "reason": third.reason
        },
        "uses": store.current_use(rule_id)["uses"],
        "status": store.current_use(rule_id)["status"],
    }

    # 次数用满之后再升格成白名单（长期），并在一个**新目的地**上试白名单的可见/可撤销。
    allowlist = store.promote(
        rung=Rung.ALLOWLIST, tool=_TOOL, target=_TARGET, approved_by="user",
        evidence="长期干这个活，升成白名单", rule_id=rule_id,
        risk="external", action_class="network",
    )
    out["allowlist"] = allowlist.to_dict()
    engine_al = _engine(store)
    after_allow = engine_al.evaluate(_TOOL, {"to": _TARGET}, _ConnectorMeta())
    out["engine_after_allowlist"] = {
        "allowed": after_allow.allowed, "rung": after_allow.rung, "reason": after_allow.reason
    }
    state = store.state()
    out["state_before_revoke"] = {
        "counts": state["counts"],
        "revision": state["revision"],
        "never_promotable": state["never_promotable"],
        "rows": [
            {
                "id": r["id"], "rung": r["rung"], "status": r["status"],
                "approved_by": r["approved_by"], "expires_at": r["expires_at"],
                "max_uses": r["max_uses"], "uses": r["uses"],
            }
            for r in state["rules"]
        ],
    }

    store.revoke(rule_id, revoked_by="user", reason="这个活结束了")
    engine_revoked = _engine(type(store)(store.path))
    after_revoke = engine_revoked.evaluate(_TOOL, {"to": _TARGET}, _ConnectorMeta())
    state_after = type(store)(store.path).state()
    out["after_revoke"] = {
        "allowed": after_revoke.allowed,
        "needs_user": after_revoke.needs_user,
        "reason": after_revoke.reason,
        "counts": state_after["counts"],
        "row": [
            {"status": r["status"], "revoked_by": r["revoked_by"], "revoke_reason": r["revoke_reason"]}
            for r in state_after["rules"]
        ],
    }

    # ── 四级语义各自的读数 ──
    replay = type(store)(store.path).replay()
    out["replay"] = {
        "seq_contiguous": replay["seq_contiguous"],
        "kinds": replay["kinds"],
        "match": replay["match"],
        "events": replay["events"],
    }

    # ── ④ 单条规则的一生：先批一次才谈升格 ──
    prec = fresh()
    try:
        prec.promote(
            rung=Rung.STANDING, tool=_TOOL, target=_TARGET, approved_by="user",
            evidence="没批过就要立常设规则", risk="external", action_class="network",
            ttl_seconds=3600.0,
        )
        out["standing_without_once"] = "allowed"
    except Exception as exc:  # noqa: BLE001 - 读数要的是原因
        out["standing_without_once"] = str(exc).split(":", 1)[0]
    out["promote_with_unknown_once_id"] = "n/a"
    try:
        prec.promote(
            rung=Rung.STANDING, tool=_TOOL, target=_TARGET, approved_by="user",
            evidence="升格一条不存在的一次批准", rule_id="r-does-not-exist",
            risk="external", action_class="network", ttl_seconds=3600.0,
        )
        out["promote_with_unknown_once_id"] = "allowed"
    except Exception as exc:  # noqa: BLE001
        out["promote_with_unknown_once_id"] = str(exc).split(":", 1)[0]

    # ── ⑤ 过期：到点之后**自动**回到审批 ──
    exp = fresh()
    exp_id, _ = exp.record_once(tool=_TOOL, target=_TARGET, risk="external", approved_by="user",
                                evidence="试短期规则")
    exp.promote(
        rung=Rung.STANDING, tool=_TOOL, target=_TARGET, approved_by="user",
        evidence="只在这一分钟内有效", rule_id=exp_id, risk="external",
        action_class="network", ttl_seconds=0.05,
    )
    engine_exp = _engine(exp)
    before_expiry = engine_exp.evaluate(_TOOL, {"to": _TARGET}, _ConnectorMeta())
    time.sleep(0.08)
    after_expiry = _engine(exp).evaluate(_TOOL, {"to": _TARGET}, _ConnectorMeta())
    out["expiry"] = {
        "before": {"allowed": before_expiry.allowed, "rung": before_expiry.rung},
        "after": {
            "allowed": after_expiry.allowed,
            "needs_user": after_expiry.needs_user,
            "status": exp.current_use(exp_id)["status"],
        },
    }

    # ── ⑥ 有人手工往文件里塞一条 exec 白名单：引擎也必须不放行 ──
    forged = fresh()
    from coworker.approval.ladder import LadderRule

    forged.rules.append(
        LadderRule(
            id="r-forged", rung=Rung.ALLOWLIST, risk_class="exec",
            tool="run_shell", target="", approved_by="nobody", evidence="手改文件",
        )
    )
    forged.save()
    engine_forged = _engine(forged)
    shell = engine_forged.evaluate("run_shell", {"command": "echo hello"})
    out["forged_exec_rule"] = {
        "allowed": shell.allowed,
        "needs_user": shell.needs_user,
        "reason": shell.reason,
        "match": type(forged)(forged.path).match("run_shell", {"command": "echo hello"}) is None,
    }

    # ── ⑦ 会话/任务级白名单与阶梯叠加：阶梯不能绕过无人值守的只读面 ──
    from coworker.permissions import Mode

    read_only = _engine(store, mode=Mode.PLAN)
    plan = read_only.evaluate("write_file", {"path": "/tmp/x", "content": ""})
    out["plan_mode_unaffected"] = {"allowed": plan.allowed, "reason": plan.reason}

    return out


def _probe_subprocess(override_root: Path | None = None) -> dict[str, Any]:
    env = {**os.environ, "COWORKER_STATE_DIR": tempfile.mkdtemp(prefix="kdna-ladder-probe-")}
    if override_root is not None:
        env["KDNA_LADDER_OVERRIDE_ROOT"] = str(override_root)
    else:
        env.pop("KDNA_LADDER_OVERRIDE_ROOT", None)
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--probe-json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"probe 子进程失败：{proc.stderr[-2000:]}")
    return json.loads(proc.stdout)


# ── 真文件注入：把 ladder.py 的判据逐个打坏 → 读数必红 → 按字节还原 ───────────

_INJECTIONS: tuple[tuple[str, str, str], ...] = (
    (
        "① 通配目标也当具名目标（check_binding 放行通配）",
        '    if any(char in text for char in _WILDCARD_CHARS):',
        '    if False and any(char in text for char in _WILDCARD_CHARS):',
    ),
    (
        "② 撤销后仍算在册（is_revoked 恒为假）",
        "    def is_revoked(self) -> bool:\n        return self.revoked_at is not None",
        "    def is_revoked(self) -> bool:\n        return False",
    ),
    (
        "③ 不可逆类也能升格（irreversible 的读绝被摘掉）",
        '    if action_class == "irreversible":',
        '    if False and action_class == "irreversible":',
    ),
    (
        "④ 升格不要求 once 先例（precedent 判据被摘掉）",
        "        if rung == Rung.STANDING or rung == Rung.ALLOWLIST:",
        "        if False and (rung == Rung.STANDING or rung == Rung.ALLOWLIST):",
    ),
    (
        "⑤ 过期后仍算在册（ttl 被忽略，永不 expires_at）",
        "        if self.ttl_seconds is None or self.ttl_seconds == NO_EXPIRY:\n            return None",
        "        if True:\n            return None",
    ),
)


def _red_for(probe: dict[str, Any], key: str) -> str:
    """把探针读数折成"应红"的一条判据——注入之后它必须为假。"""

    if key == "binding":
        return probe["binding"]["*"] != "named" or probe["binding"]["example.test"] != "bare_domain_target"
    if key == "revoke":
        return (
            probe["after_revoke"]["allowed"] is True
            or probe["after_revoke"]["counts"]["active"] != 0
        )
    if key == "irreversible":
        # 判据不是"随便红一条"——必须是**那一条**读绝（never_promotable_irreversible）。
        # 把读绝摘掉之后，接手的会是别的封顶理由（exec 那一条），读数就不是"不可逆类
        # 永不可升格"了，所以这里必须要求它逐字等于那一个原因。
        return (
            probe["irreversible_promotions"]["allowlist"] != "never_promotable_irreversible"
            or probe["irreversible_promotions"]["standing"] != "never_promotable_irreversible"
        )
    if key == "precedent":
        return probe["standing_without_once"] == "allowed"
    if key == "expiry":
        return probe["expiry"]["after"]["allowed"] is True
    raise KeyError(key)


def _projection(probe: dict[str, Any], what: str) -> Any:
    """某一行的判据投影：只取那一条判据真正看的东西。

    注入对照要证明的是"这条判据被打坏之后它那一行会红，还原之后逐字回到基线"。探针里
    另有时间戳 / 计数这类**每次跑都会变**的字段，所以对账比的是判据投影，不是整袋读数。
    """

    if what == "binding":
        return dict(probe["binding"])
    if what == "irreversible":
        return dict(probe["irreversible_promotions"])
    if what == "precedent":
        return [probe["standing_without_once"], probe["promote_with_unknown_once_id"]]
    if what == "revoke":
        return [
            probe["after_revoke"]["allowed"],
            probe["after_revoke"]["needs_user"],
            probe["after_revoke"]["reason"],
            probe["after_revoke"]["counts"],
        ]
    if what == "expiry":
        return [
            probe["expiry"]["before"],
            probe["expiry"]["after"]["allowed"],
            probe["expiry"]["after"]["needs_user"],
            probe["expiry"]["after"]["status"],
        ]
    raise KeyError(what)


def run_injections(base: dict[str, Any]) -> None:
    original = _LADDER_PATH.read_bytes()
    before_sha = hashlib.sha256(original).hexdigest()
    print(f"· ladder.py 注入前 sha256: {before_sha}（只读隔离副本注入，不修改仓库源文件）")
    targets = ("binding", "revoke", "irreversible", "precedent", "expiry")
    with tempfile.TemporaryDirectory(prefix="kdna-ladder-negctl-") as tmp:
        copy_root = Path(tmp) / "kdna-work"
        shutil.copytree(
            _REPO / "kdna-work" / "coworker",
            copy_root / "coworker",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        copy_ladder = copy_root / "coworker" / "approval" / "ladder.py"
        for (label, needle, replacement), key in zip(_INJECTIONS, targets):
            source = original.decode("utf-8")
            if needle not in source:
                check(f"注入对照：{label}", False, "锚点没找到——注入本身没打出去")
                continue
            copy_ladder.write_bytes(source.replace(needle, replacement, 1).encode("utf-8"))
            try:
                damaged = _probe_subprocess(override_root=copy_root)
                red = _red_for(damaged, key)
            except SystemExit as exc:
                red = True
                damaged = {"error": str(exc)[:200]}
            copy_ladder.write_bytes(original)
            try:
                restored = _probe_subprocess(override_root=copy_root)
                baseline_ok = _projection(restored, key) == _projection(base, key)
                baseline_detail = "隔离副本还原后判据投影回到基线"
            except SystemExit as exc:
                baseline_ok = False
                baseline_detail = f"还原后探针跑不起来：{exc}"[:160]
            check(
                f"注入对照：{label} → 对应读数必红，且隔离副本还原后回到基线",
                red and baseline_ok,
                f"红={red}；{baseline_detail}",
            )
    after_sha = hashlib.sha256(_LADDER_PATH.read_bytes()).hexdigest()
    print(f"· ladder.py 注入后 sha256: {after_sha}")
    check("注入对照：仓库 ladder.py 全程未修改", before_sha == after_sha, f"{before_sha[:12]}…{before_sha[-6:]}")


def main() -> int:  # noqa: C901 - 证据脚本，顺序直白比抽象重要
    _banner("0. 事件形状：与 B4/B7 的项目事件流字段逐个相同")
    probe = _probe_subprocess()
    check(
        "阶梯事件的字段与项目事件流逐个相同（可回放的前提）",
        probe["event_shape_matches_project_stream"] is True,
    )
    _dump("可升格面（risk.py 五类）", probe["promotable"])
    check(
        "exec / write_local 封顶在 once（不可升格），external / egress 能到 allowlist",
        probe["promotable"]["exec"] == ["once"]
        and probe["promotable"]["write_local"] == ["once"]
        and probe["promotable"]["external"] == ["once", "standing", "allowlist"]
        and probe["promotable"]["egress"] == ["once", "standing", "allowlist"],
        json.dumps(probe["promotable"], ensure_ascii=False),
    )

    _banner("1. 正向链路：一次批准 → 常设规则 → 白名单 的原始读数")
    _dump("批之前（引擎问人）", probe["before_any_rule"])
    check(
        "还没批过：越权动作一律回到审批（needs_user）",
        probe["before_any_rule"]["allowed"] is False
        and probe["before_any_rule"]["needs_user"] is True,
        probe["before_any_rule"]["reason"],
    )
    _dump("一次批准（once）事件", probe["once"])
    check(
        "once 留痕带齐 谁/何时/依据（升格的依据就是它）",
        probe["once"]["event"]["refs"]["approved_by"] == "user"
        and bool(probe["once"]["event"]["refs"]["evidence"])
        and bool(probe["once"]["event"]["at"]),
        f"rule_id={probe['once']['rule_id']}",
    )
    _dump("常设规则（standing）", probe["standing"])
    check(
        "standing 绑具名目标 + 带有效期与次数上限",
        probe["standing"]["target"] == _TARGET
        and probe["standing"]["expires_at"] is not None
        and probe["standing"]["max_uses"] == 2,
        f"expires_at={probe['standing']['expires_at']} max_uses={probe['standing']['max_uses']}",
    )
    _dump("引擎读数（同一个目的地 / 另一个目的地 / 用满之后）", probe["engine_after_standing"])
    check(
        "同一个具名目的地：不再问人（rung=standing）",
        probe["engine_after_standing"]["same_target_1"]["allowed"] is True
        and probe["engine_after_standing"]["same_target_1"]["rung"] == "standing",
        probe["engine_after_standing"]["same_target_1"]["reason"],
    )
    check(
        "换一个目的地：仍然回到审批（规则绑的是这一个目标）",
        probe["engine_after_standing"]["other_target"]["allowed"] is False
        and probe["engine_after_standing"]["other_target"]["needs_user"] is True,
    )
    check(
        "次数用满：自动回到审批（status=exhausted）",
        probe["engine_after_standing"]["same_target_3_after_max_uses"]["allowed"] is False
        and probe["engine_after_standing"]["same_target_3_after_max_uses"]["needs_user"] is True
        and probe["engine_after_standing"]["status"] == "exhausted",
        f"uses={probe['engine_after_standing']['uses']} status={probe['engine_after_standing']['status']}",
    )
    _dump("白名单（allowlist）", probe["allowlist"])
    check(
        "allowlist 是长期的（expires_at=null）但仍然是一条在册、可见的条目",
        probe["allowlist"]["rung"] == "allowlist"
        and probe["allowlist"]["expires_at"] is None
        and probe["allowlist"]["approved_by"] == "user",
        f"revision={probe['state_before_revoke']['revision']}",
    )
    _dump("引擎读数（白名单生效）", probe["engine_after_allowlist"])
    check(
        "白名单生效：同一个目的地不再问人",
        probe["engine_after_allowlist"]["allowed"] is True
        and probe["engine_after_allowlist"]["rung"] == "allowlist",
        probe["engine_after_allowlist"]["reason"],
    )

    _banner("2. 可见性：一次读出'有哪些常设规则/白名单、谁批的、什么时候到期'")
    _dump("ladder_state（撤销前）", probe["state_before_revoke"])
    check(
        "读数与事件流同源：按 seq 重放与现状逐字对账",
        probe["replay"]["match"] is True and probe["replay"]["seq_contiguous"] is True,
        f"kinds={probe['replay']['kinds']}",
    )
    check(
        "读数里写清了永不可升格的类（exec / write_local / irreversible）",
        probe["state_before_revoke"]["never_promotable"]["risk_classes"]
        == ["exec", "read", "write_local"]
        and probe["state_before_revoke"]["never_promotable"]["action_classes"] == ["irreversible"],
        json.dumps(probe["state_before_revoke"]["never_promotable"], ensure_ascii=False),
    )

    _banner("3. 撤销真生效（施工单硬读数）")
    _dump("撤销后引擎与状态", probe["after_revoke"])
    check(
        "撤销之后**下一次**同类动作重新回到审批",
        probe["after_revoke"]["allowed"] is False
        and probe["after_revoke"]["needs_user"] is True
        and probe["after_revoke"]["reason"] == "需要你确认",
        probe["after_revoke"]["reason"],
    )
    check(
        "撤销之后在册条数归零，且撤销留痕带撤销人/原因",
        probe["after_revoke"]["counts"]["active"] == 0
        and probe["after_revoke"]["counts"]["revoked"] == 1
        and probe["after_revoke"]["row"][0]["status"] == "revoked"
        and probe["after_revoke"]["row"][0]["revoked_by"] == "user",
        json.dumps(probe["after_revoke"]["counts"], ensure_ascii=False),
    )

    _banner("4. 负向对照（施工单指定 5 条，逐条打真模块）")
    _dump("① 具名目标判定", probe["binding"])
    check(
        "① 负向：standing/allowlist 绑通配或裸域名 → 必红",
        probe["binding"]["*"] == "wildcard_target"
        and probe["binding"]["*.example.test"] == "wildcard_target"
        and probe["binding"]["https://*.example.test/x"] == "wildcard_target"
        and probe["binding"]["example.test"] == "bare_domain_target"
        and probe["binding"]["api.example.test"] == "bare_domain_target"
        and probe["binding"][""] == "empty_target"
        and probe["binding"]["https://example.test/one"] == "named"
        and probe["binding"]["to:ops@example.test"] == "named",
        json.dumps(probe["binding"], ensure_ascii=False),
    )
    _dump("② 撤销后读数", probe["after_revoke"])
    check(
        "② 负向：撤销后仍放行 → 必红（本次读数是「回到审批」）",
        probe["after_revoke"]["allowed"] is False,
    )
    _dump("③ 不可逆类的升格请求", probe["irreversible_promotions"])
    check(
        "③ 负向：不可逆类被升格成 allowlist → 必红（never_promotable_irreversible）",
        probe["irreversible_promotions"]["allowlist"] == "never_promotable_irreversible"
        and probe["irreversible_promotions"]["standing"] == "never_promotable_irreversible",
        json.dumps(probe["irreversible_promotions"], ensure_ascii=False),
    )
    check(
        "③b exec / write_local 封顶在 once（never_promotable_exec / risk_class_caps_at_once）",
        probe["exec_promotions"]["allowlist"] == "never_promotable_exec"
        and probe["write_local_promotions"]["allowlist"] == "risk_class_caps_at_once",
        f"exec={probe['exec_promotions']['allowlist']} write_local={probe['write_local_promotions']['allowlist']}",
    )
    check(
        "③c 升格缺「谁批的/依据什么」 → 必红",
        probe["missing_attribution"]["no_approver"] == "no_approver"
        and probe["missing_attribution"]["no_evidence"] == "no_evidence",
        json.dumps(probe["missing_attribution"], ensure_ascii=False),
    )
    check(
        "④ 负向：升格事件缺失/乱序 → 必红（没有 once 先例 / 升格不存在的留痕）",
        probe["standing_without_once"] == "no_once_precedent"
        and probe["promote_with_unknown_once_id"] == "no_once_precedent",
        f"without_once={probe['standing_without_once']} unknown_id={probe['promote_with_unknown_once_id']}",
    )
    _dump("⑤ 过期前后的读数", probe["expiry"])
    check(
        "⑤ 负向：过期后仍放行 → 必红（status=expired，回到审批）",
        probe["expiry"]["before"]["allowed"] is True
        and probe["expiry"]["after"]["allowed"] is False
        and probe["expiry"]["after"]["needs_user"] is True
        and probe["expiry"]["after"]["status"] == "expired",
        json.dumps(probe["expiry"], ensure_ascii=False),
    )
    _dump("⑥ 手工塞进文件的一条 exec 白名单", probe["forged_exec_rule"])
    check(
        "⑥ 负向：手工塞进文件的 exec 白名单也不放行（可升格面是代码常量，不是文件内容）",
        probe["forged_exec_rule"]["allowed"] is False
        and probe["forged_exec_rule"]["match"] is True,
        probe["forged_exec_rule"]["reason"],
    )
    check(
        "⑦ 阶梯不碰只读模式：plan 模式下写文件仍然被拒",
        probe["plan_mode_unaffected"]["allowed"] is False,
        probe["plan_mode_unaffected"]["reason"],
    )

    _banner("5. 真文件注入（5 条：各自打坏 → 对应读数必红 → 按字节还原）")
    run_injections(probe)

    failures = [row for row in _REPORT if not row["ok"]]
    print(f"\n{'─' * 72}\n{len(_REPORT) - len(failures)}/{len(_REPORT)} 通过")
    return 1 if failures else 0


if __name__ == "__main__":
    if "--probe-json" in sys.argv:
        print(json.dumps(run_probe(), ensure_ascii=False, default=str))
        raise SystemExit(0)
    raise SystemExit(main())
