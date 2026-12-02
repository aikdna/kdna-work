# `session-contract@1` 最小 SDK（Python）

一个**薄客户端**，给任何宿主（桌面侧车、手机端桥、第三方脚本）用。它只依赖标准库，
**不 import 服务端代码**——SDK 与实现之间只有契约。

- 契约文档：`docs/session-contract-1.md`
- 机检副本：`contracts/session-contract.json`
- 契约门：`scripts/check_session_contract.py`（`make lint` 会调）

## 用法

```python
from kdna_session_client import ProjectSessionClient, SessionRefused

host = ProjectSessionClient("http://127.0.0.1:8765", viewer=doer, host="third-party")

session = host.create(project_id, agent_id=doer, title="第 1 讲讲稿")["session"]
host.send(project_id, session, "ask", to=coord, question="封面用哪个色系？")
rows = host.resume(project_id, session, after=0)     # 断线重连：按 seq 续传
host.close(project_id, session, reason="这一讲收工")
```

要点（都是**服务端定的**，客户端只是视图）：

| 事情 | 谁决定 |
|---|---|
| 说话人（`frm`） | 服务端按会话绑定注入（载荷里的 `frm` 一律被忽略） |
| 契约版本 | 客户端声明；不匹配服务端**具名拒绝**，不静默降级 |
| 续传游标 | 服务端在窗口 `(after, head_seq]` 上现算；有洞不装成重放 |
| 可见性 | 服务端 `_message_scope`；看不到的位次进 `omitted[]`，不是"丢了" |

## 拒绝

所有拒绝都是具名的（`SessionRefused`），按 `code` 分支即可，别去解析中文提示：

```python
try:
    host.events(project_id, session, after=0)
except SessionRefused as exc:
    if exc.code == "RESUME_POINT_INVALID":
        ...                     # after 超出 [0, head_seq]
    elif exc.code == "SEQ_GAP_DETECTED":
        snapshot = host.snapshot(project_id, session)      # 有洞就别重放，取快照
```

完整的码表在契约文档 §6 / `contracts/session-contract.json` 的 `refusals`。

## 可跑的例子

`example_session.py` 对着一个**已经在跑**的本机侧车跑一遍完整生命周期（建 → 发五类事件 → 按
`seq` 订阅 → 续传 → 关闭 → 归档），全部原始响应打在 stdout：

```bash
python3 sdk/python/example_session.py \
    --base-url http://127.0.0.1:8765 \
    --project p0123456789ab \
    --agent j-abc-1234 \
    --viewer j-abc-1234
```

它需要真侧车（本单不启动 `:8765`，那是 Owner 的 dev 实例端口），所以它是**手动工具**，
不在 `make e2e` 里。自足的正负对照在 `e2e-workspace/verify_session_contract.py`。
