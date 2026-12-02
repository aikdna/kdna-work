"""``session-contract@1`` SDK 的手动用例 —— 对着一个**已经在跑**的侧车跑完整生命周期。

它**不是** e2e 门（那一条在 ``e2e-workspace/verify_session_contract.py``，自足、不开真端口）：
这里要的是"宿主拿真侧车试一把"的入口，所以需要 ``--base-url`` 指到一个活着的服务端。

用法::

    python3 sdk/python/example_session.py --base-url http://127.0.0.1:8765 \
        --project p0123456789ab --agent j-abc-1234 --viewer j-abc-1234

每一步的**原始 JSON 响应**都打在 stdout 上（去复核的人不需要相信这段脚本的总结）。
凭据只从 ``--token`` 或环境变量 ``KDNWORK_SIDECAR_TOKEN`` 读，**不回显、不写日志**。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kdna_session_client import ProjectSessionClient, SessionRefused  # noqa: E402


def _show(label: str, payload: object) -> None:
    print(f"\n──── {label} ────")
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def main() -> int:
    parser = argparse.ArgumentParser(description="session-contract@1 手动用例")
    parser.add_argument("--base-url", default="http://127.0.0.1:8765")
    parser.add_argument("--project", required=True, help="项目 id（p<12 hex>）")
    parser.add_argument("--agent", required=True, help="会话绑定的成员 id（j-… / r-…）")
    parser.add_argument("--viewer", default="", help="以谁的身份读写（默认 = --agent）")
    parser.add_argument("--host", default="third-party", help="声明宿主类型")
    parser.add_argument("--token", default=os.environ.get("KDNWORK_SIDECAR_TOKEN", ""))
    args = parser.parse_args()

    viewer = args.viewer or args.agent
    host = ProjectSessionClient(
        args.base_url, token=args.token, viewer=viewer, host=args.host
    )
    print(f"§ 宿主 {args.host} → {args.base_url}；token={'present' if args.token else 'none'}")

    created = host.create(args.project, agent_id=args.agent, title="SDK 用例")
    _show("1. 建会话", created)
    session = created["session"]
    sid = session["id"]

    for kind, payload in (
        ("ask", {"to": viewer, "question": "这条问是发给自己的吗？"}),
    ):
        try:
            _show(f"2. 追加 {kind}", host.send(args.project, session, kind, **payload))
        except SessionRefused as exc:
            print(f"\n──── 2. 追加 {kind} 被具名拒绝 ────\n{exc.code}: {exc}")

    _show("3. 订阅（从会话水位起）", host.events(args.project, session))
    _show("4. 续传（after=0）", host.resume(args.project, session, after=0))
    _show("5. 关闭", host.close(args.project, session, reason="SDK 用例收工"))
    try:
        host.send(args.project, sid, "ask", to=viewer, question="关掉之后还能发吗？")
    except SessionRefused as exc:
        print(f"\n──── 6. 关闭后追加被具名拒绝 ────\n{exc.code}: {exc}")
    _show("7. 归档", host.archive(args.project, session))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
