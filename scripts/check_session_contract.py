"""会话契约门 ``session-contract@1`` —— 代码 / 契约 / 文档 / SDK 必须同时改，不许"只写在文档里"。

它核六件事（每件都是"对不上就红"）：

1. **契约名与版本**：`contracts/session-contract.json` 的 `contract` / `version` 必须逐字等于
   `coworker.projects.session` 里的常量；
2. **枚举对齐**：生命周期状态 / 宿主类型 / 事件类型 / 拒绝码（含 HTTP 状态）必须与代码**逐个相等**
   ——事件类型还要等于 `MessageKind`（**只有 B4 的五类**，不许这一版偷偷加第六类）；
3. **端点对齐**：契约里列的每条 `method + path` 必须在 `coworker/server/app.py` 里找得到
   （契约不能声明一个不存在的端点，反之也不能有未声明的会话端点）；
4. **真实载荷校验**：真起一个项目 + 一个会话，把返回的四类载荷按契约里的 schema 校一遍
   （`additionalProperties: false`：多一个字段就红——契约是冻结的）；
5. **文档与 SDK 对齐**：契约文档必须点名这一版；SDK 必须声明同一个契约名与同一张拒绝码表
   （SDK 是另一个消费者，它漂了就是两个版本）；
6. **负向对照**：把契约/载荷各自打坏一遍，门必须红（判据有牙的证据，不是"我写了检查"）。

跑：``python scripts/check_session_contract.py``（``make lint`` 会调它）。
schema 校验复用 ``scripts/check_project_contract.py`` 里的那个子集实现——**一份实现，两处契约**。
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "kdna-work"))
sys.path.insert(0, str(REPO / "scripts"))

from check_project_contract import ContractError, validate  # noqa: E402 - 复用同一份子集校验器

CONTRACT_PATH = REPO / "contracts" / "session-contract.json"
DOC_PATH = REPO / "docs" / "session-contract-1.md"
APP_PATH = REPO / "kdna-work" / "coworker" / "server" / "app.py"
SDK_PATH = REPO / "sdk" / "python" / "kdna_session_client.py"


def _fail(message: str) -> None:
    raise ContractError(message)


def load_contract() -> dict[str, Any]:
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def check_constants(contract: dict[str, Any], session: Any) -> None:
    if contract.get("contract") != session.SESSION_CONTRACT:
        _fail(
            f"契约名不一致：JSON={contract.get('contract')!r} "
            f"代码={session.SESSION_CONTRACT!r}"
        )
    if contract.get("version") != session.SESSION_CONTRACT_VERSION:
        _fail(
            f"契约版本不一致：JSON={contract.get('version')!r} "
            f"代码={session.SESSION_CONTRACT_VERSION!r}"
        )
    print(
        f"✓ 契约名与版本对齐（{session.SESSION_CONTRACT} / version "
        f"{session.SESSION_CONTRACT_VERSION}）"
    )


def check_enums(contract: dict[str, Any], session: Any) -> None:
    from coworker.projects import MessageKind

    pairs = [
        ("lifecycle.states", contract["lifecycle"]["states"], list(session.SESSION_STATES)),
        ("host_kinds", contract["host_kinds"], list(session.SESSION_HOST_KINDS)),
        ("message_kinds", contract["message_kinds"], [k.value for k in MessageKind]),
    ]
    for label, declared, code in pairs:
        if list(declared) != list(code):
            _fail(f"{label}: 契约={list(declared)} 代码={list(code)}")
    if len(contract["message_kinds"]) != 5:
        _fail(
            f"事件类型必须**只有** B4 的五类，契约里是 {len(contract['message_kinds'])} 类"
            "——这一版不许另造事件类型"
        )
    declared_refusals = {
        code: int(spec["http"]) for code, spec in contract["refusals"].items()
    }
    if declared_refusals != dict(session.REFUSAL_HTTP):
        _fail(
            "拒绝码/状态码不一致：\n"
            f"  契约={declared_refusals}\n  代码={dict(session.REFUSAL_HTTP)}"
        )
    print(
        f"✓ {len(pairs)} 组枚举 + {len(declared_refusals)} 个拒绝码与代码逐个相等"
        f"（事件类型恰好 5 类）"
    )


def check_endpoints(contract: dict[str, Any]) -> None:
    source = APP_PATH.read_text(encoding="utf-8")
    for row in contract["endpoints"]:
        decorator = f'@app.{row["method"]}("{row["path"]}")'
        if decorator not in source:
            _fail(f"契约声明的端点在 app.py 里找不到：{decorator}")
    declared = {row["path"] for row in contract["endpoints"]}
    pairs = {(row["method"], row["path"]) for row in contract["endpoints"]}
    if len(pairs) != len(contract["endpoints"]):
        _fail("契约 endpoints 里有重复的 (method, path)")
    # 反向：app.py 里不许有**未声明**的会话端点（漏登记就是漂移）。
    found = set(re.findall(r'@app\.(?:get|post|patch|delete)\("(/v1/projects/\{project_id\}/sessions[^"]*)"\)', source))
    undeclared = sorted(found - declared)
    if undeclared:
        _fail(f"app.py 里有没写进契约的会话端点: {undeclared}")
    print(f"✓ {len(contract['endpoints'])} 条端点与 app.py 双向对齐（无未声明端点）")


def check_doc_and_sdk(contract: dict[str, Any], session: Any) -> None:
    doc = DOC_PATH.read_text(encoding="utf-8")
    if session.SESSION_CONTRACT not in doc:
        _fail(f"契约文档 {DOC_PATH.name} 没有点名 {session.SESSION_CONTRACT}")
    sdk = SDK_PATH.read_text(encoding="utf-8")
    if f'SESSION_CONTRACT = "{session.SESSION_CONTRACT}"' not in sdk:
        _fail(f"SDK 没有声明同一个契约名（{session.SESSION_CONTRACT}）")
    missing = [code for code in session.REFUSAL_HTTP if f'"{code}"' not in sdk]
    if missing:
        _fail(f"SDK 的拒绝码表少了这几个：{sorted(missing)}（SDK 是另一个消费者，漂了就是两个版本）")
    print(f"✓ 文档点名这一版；SDK 的契约名与 {len(session.REFUSAL_HTTP)} 个拒绝码逐个对上")


def _probe_service(state: str) -> dict[str, Any]:
    """真起一个项目 + 一个会话，把契约声明的四类载荷读出来。"""

    from coworker.projects import (
        CreatedBy,
        ProjectService,
        ProjectSessionService,
        ProjectSessionStore,
        ProjectStore,
    )

    root = Path(state)
    service = ProjectService(ProjectStore(root / "projects"), None, owner="owner")
    project = service.start_project("契约样例", workspace=str(root / "ws"), owner="owner")
    service.plan_roles(project.id, [{"id": "script", "title": "讲稿"}])
    coord = project.coordinator_agent_id
    doer = service.add_member(
        project.id, name="讲稿员", role_id="script", domain="讲稿",
        by=CreatedBy.AGENT.value, actor=coord,
    )["agent"].id
    sessions = ProjectSessionService(service, ProjectSessionStore(root / "project-sessions"))

    created = sessions.create(
        project.id, agent_id=doer, viewer="owner", contract="session-contract@1",
        host="desktop", by="user",
    )
    # **"会话不进用户可见的消息流"**：建会话不许往五类事件流里写任何东西（那是实现细节）。
    after_create_seq = int(service.store.get(project.id).seq)
    after_create_messages = len(service.store.get(project.id).messages)
    sid = created["session"]["id"]
    asked = sessions.append(
        project.id, sid, viewer=doer, contract="session-contract@1", kind="ask",
        payload={"to": coord, "question": "先做哪一讲？"},
    )
    events = sessions.events(
        project.id, sid, viewer=doer, contract="session-contract@1", after=0
    )
    descriptor = sessions.detail(
        project.id, sid, viewer=doer, contract="session-contract@1"
    )
    listing = sessions.listing(project.id, viewer="owner", contract="session-contract@1")
    try:
        sessions.events(
            project.id, sid, viewer=doer, contract="session-contract@9", after=0
        )
        raise ContractError("负向对照失败：契约版本不匹配竟然没有被拒")
    except Exception as exc:  # noqa: BLE001 - 契约门只要"拒没拒"与码
        if getattr(exc, "code", "") != "CONTRACT_VERSION_MISMATCH":
            raise
        refusal = exc.to_dict()
    return {
        "create": created,
        "append": asked,
        "events": events,
        "descriptor": descriptor,
        "listing": listing,
        "refusal": refusal,
        "seq_before_create": int(project.seq),
        "seq_after_create": after_create_seq,
        "messages_after_create": after_create_messages,
    }


def check_payloads(contract: dict[str, Any], probe: dict[str, Any]) -> None:
    payloads = contract["payloads"]
    validate(probe["create"], payloads["create_response"])
    validate(probe["append"], payloads["append_response"])
    validate(probe["events"], payloads["events_response"])
    validate(probe["refusal"], payloads["refusal_response"])
    # 描述符与列表：顶层没单列 schema，但内嵌的会话记录必须有确定的形状。
    for label in ("descriptor", "listing"):
        if label == "descriptor":
            validate(probe[label]["session"], payloads["session_record"])
        else:
            for row in probe[label]["sessions"]:
                if not set(row) <= {
                    "id", "agent_id", "host", "state", "created_seq", "created_at",
                }:
                    _fail(f"列出会话的行出现了未声明字段: {sorted(row)}")
                if session_row_bad(row):
                    _fail(f"列出会话的行形状不对: {row}")
    validate(probe["events"]["session"], payloads["session_record"])
    for row in probe["events"]["events"]:
        validate(row, payloads["event_row"])
    validate(probe["append"]["event"], payloads["event_row"])
    if probe["seq_after_create"] != probe["seq_before_create"] or probe["messages_after_create"]:
        _fail(
            "建会话往权威事件流里写了东西：seq "
            f"{probe['seq_before_create']} → {probe['seq_after_create']}，"
            f"messages={probe['messages_after_create']}——会话是实现层，不进用户可见的消息流"
        )
    print(
        f"✓ 真实载荷过契约 schema（{len(probe['events']['events'])} 条事件 + 会话记录 + "
        f"{len(probe['listing']['sessions'])} 条列表行 + 具名拒绝）"
    )
    print(
        f"✓ 建会话没有污染权威事件流（seq 仍是 {probe['seq_after_create']}，"
        "消息流里没有多出一条）"
    )


def session_row_bad(row: dict[str, Any]) -> bool:
    import re as _re

    return not (
        _re.match(r"^s[0-9a-f]{12}$", str(row.get("id", "")))
        and str(row.get("state", "")) in ("open", "closed", "archived")
        and isinstance(row.get("created_seq"), int)
    )


def negative_controls(contract: dict[str, Any], probe: dict[str, Any], session: Any) -> None:
    """门自己也要证明有牙：契约与载荷各自打坏一次，必须红。"""

    damaged = json.loads(json.dumps(contract))
    damaged["contract"] = "session-contract@2"
    try:
        check_constants(damaged, session)
    except ContractError:
        print("✓ 负向对照：契约名漂成 session-contract@2 → 门红")
    else:
        _fail("负向对照失败：契约名漂了竟然通过")

    damaged = json.loads(json.dumps(contract))
    damaged["message_kinds"] = [*damaged["message_kinds"], "ping"]
    try:
        check_enums(damaged, session)
    except ContractError:
        print("✓ 负向对照：事件类型偷偷加第六类 → 门红")
    else:
        _fail("负向对照失败：加了第六类事件竟然通过")

    damaged = json.loads(json.dumps(contract))
    damaged["refusals"]["SESSION_NOT_AUTHORIZED"]["http"] = 200
    try:
        check_enums(damaged, session)
    except ContractError:
        print("✓ 负向对照：把越权拒绝改成 200（放行）→ 门红")
    else:
        _fail("负向对照失败：越权拒绝被改成 200 竟然通过")

    damaged = json.loads(json.dumps(contract))
    damaged["endpoints"].append({"method": "post", "path": "/v1/projects/{project_id}/sessions/{session_id}/ping", "op": "ghost"})
    try:
        check_endpoints(damaged)
    except ContractError:
        print("✓ 负向对照：契约声明了一条不存在的端点 → 门红")
    else:
        _fail("负向对照失败：幽灵端点竟然通过")

    broken = json.loads(json.dumps(probe["events"]))
    broken["unexpected_field"] = 1
    try:
        validate(broken, contract["payloads"]["events_response"])
    except ContractError:
        print("✓ 负向对照：载荷多出一个未声明字段 → 门红（契约是冻结的）")
    else:
        _fail("负向对照失败：未声明字段竟然通过")

    broken_row = json.loads(json.dumps(probe["events"]["events"][0]))
    broken_row["seq"] = 0
    try:
        validate(broken_row, contract["payloads"]["event_row"])
    except ContractError:
        print("✓ 负向对照：事件位次 0（不在 1..n）→ 门红")
    else:
        _fail("负向对照失败：seq=0 竟然通过")

    bad_refusal = json.loads(json.dumps(probe["refusal"]))
    bad_refusal["refused"] = False
    try:
        validate(bad_refusal, contract["payloads"]["refusal_response"])
    except ContractError:
        print("✓ 负向对照：具名拒绝被改成 refused=false → 门红")
    else:
        _fail("负向对照失败：拒绝被改成非拒绝竟然通过")


def main() -> int:
    from coworker.projects import session as session_mod

    contract = load_contract()
    check_constants(contract, session_mod)
    check_enums(contract, session_mod)
    check_endpoints(contract)
    check_doc_and_sdk(contract, session_mod)

    state = tempfile.mkdtemp(prefix="kdna-session-contract-")
    os.environ["COWORKER_STATE_DIR"] = state
    probe = _probe_service(state)
    check_payloads(contract, probe)
    negative_controls(contract, probe, session_mod)

    print("✓ 会话契约门通过（session-contract@1）")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ContractError as exc:
        print(f"✗ 会话契约门红：{exc}", file=sys.stderr)
        raise SystemExit(1)
