# 会话契约 `session-contract@1`

**这一版是什么**：一份**版本化的会话契约**（会话的生命周期、消息与事件形状、断线重连语义、
版本协商），一个按它实现的**服务端面**（`/v1/projects/{project_id}/sessions…`），一个能被桌面 /
手机 / 第三方宿主直接用的**薄 SDK**（`sdk/python/kdna_session_client.py`）。

**这一版不是什么**：不是新的用户可见对象，不是新的事件类型，不是第二条状态。

- 用户可见对象仍然只有 **员工 / 项目 / 任务 / 产物**（模型定义见 `contracts/project-object-model.schema.json`）。**"会话 / 线程"是实现层的**：
  它是"某个 Agent 在某个项目里的上下文载体"，用户不感知、也不这么命名它。
- 事件类型**仍然只有 B4 的五类**：`ask` / `answer` / `dispatch` / `report` / `review`。
  这一版**没有**新增事件类型，也**没有**把"会话已创建"写进用户看得到的消息流（那是实现细节，
  记在会话注册表里）。
- 权威状态**只有服务端的两份文件**：事件流在项目文件，会话身份在会话注册表。客户端是视图。

机检副本：`contracts/session-contract.json`；门：`scripts/check_session_contract.py`
（`make lint` 会调它，`make e2e` 里 `verify_session_contract.py` 会按它跑正负对照）。
**改这份契约必须同时改那两处，否则门红。**

---

## 1. 身份与绑定（不可变）

```json
{
  "id": "s3f1c0a4b77de",
  "project_id": "p9c1…",
  "agent_id": "j-0984-c8f6",
  "contract": "session-contract@1",
  "host": "desktop",
  "state": "open",
  "created_by": "user",
  "created_seq": 0
}
```

- `id` 形如 `^s[0-9a-f]{12}$`：**不可变、不复用**。它出现在协议与审计里，不出现在用户文案里。
- **不可变绑定** = `project_id` / `agent_id` / `contract` / `host` / `created_seq`。
  服务端在任何写路径上逐字比对；改动即 `SESSION_BINDING_MISMATCH`——"换个人接着用这个会话"
  不是合法操作，要换人就开新会话。
- `host` 只有三个值：`desktop` / `mobile` / `third-party`。宿主必须声明自己是什么，
  不认识就拒（`HOST_NOT_RECOGNIZED`），不是"默认放行"。
- `created_seq` 是这个会话开启时**权威事件流的水位**：客户端不传 `after` 时从这里续。

## 2. 生命周期

| 动作 | 端点 | 前置 | 结果 | 谁能做 |
|---|---|---|---|---|
| 创建 | `POST …/sessions` | 项目在岗、成员在岗 | `state=open` | 用户 / 项目负责人 / 成员本人 |
| 追加消息 | `POST …/sessions/{id}/messages` | `state=open`、项目在岗 | 权威事件流 +1（`seq` 递增） | **只有**会话绑定的那个成员 |
| 订阅事件 | `GET …/sessions/{id}/events` | — | 重放或快照（见 §4） | 项目内成员（按 B4 可见性）/ 用户 |
| 关闭 | `POST …/sessions/{id}/close` | 未归档 | `state=closed`（**仍可读**） | 本人 / 负责人 / 用户 |
| 归档 | `POST …/sessions/{id}/archive` | — | `state=archived`（终态，**归档不删**） | 本人 / 负责人 / 用户 |

- `close` 与 `archive` 都**幂等**：重复调不报错、不改别人的东西。
- 关闭之后仍可订阅：留痕要留完整，读取不受状态影响。
- **一个会话的关闭/归档不改项目**，也不删任何消息——消息本来就在项目文件里。

## 3. 消息与事件形状（复用 B4，不另造一套）

追加时的请求体：

```json
{"viewer": "j-0984-c8f6", "contract": "session-contract@1", "kind": "dispatch",
 "payload": {"to": "j-0984-c8f6", "title": "第 1 讲讲稿", "criteria": ["每页只讲一个点"]}}
```

各类型必填（缺一项即 `PAYLOAD_INVALID`，并列出缺了哪几项）：

| `kind` | 必填 | 说明 |
|---|---|---|
| `ask` | `to`, `question` | 可选 `refs`, `visibility` |
| `answer` | `to_ask`, `answer` | 可选 `to`, `refs` |
| `dispatch` | `to`, `title` | 可选 `instructions`, `criteria`, `criteria_refs` |
| `report` | `task_id`, `summary` | 可选 `detail`, `artifacts`, `evidence` |
| `review` | `task_id`, `verdict` | 可选 `reason` |

**说话人由服务端注入**：`frm` 永远等于会话绑定的 `agent_id`。载荷里写什么都不作数——这一条让
"宿主只是视图"变成结构事实。追加走的是 B4 的写面（`ProjectService.ask/answer/…`），
所以**既有闸门一条都没少**：可见性、越权审批、判据、自审、任务状态全部照旧。

事件形状（订阅返回的每一行）：

```json
{"seq": 3, "id": "e0003", "session_id": "s3f1…", "project_id": "p9c1…",
 "kind": "dispatch", "frm": "j-0984-47ee", "to": "j-0984-c8f6",
 "visibility": "conclusion", "body": "第 1 讲讲稿", "refs": {"task_id": "t-…"},
 "at": 1790…, "scope": "conclusion"}
```

`seq` 口径沿用 B4：**权威事件流里 1..n 单调连续**，重放按它排序。`visibility` 沿用 B4 的两值
（`conclusion` / `process`），判定只有一份实现（`ProjectService._message_scope`）——会话面
**不写第二套"谁能看"**。

## 4. 断线 / 重连：重放与快照的边界

订阅请求：`GET …/sessions/{id}/events?viewer=…&contract=…&after=<seq>`

| 概念 | 定义 |
|---|---|
| 游标 | `after`（整型 seq）。**不传 = 用会话水位 `created_seq`**；传 `0` = 从项目开头。 |
| 窗口 | `(after, head_seq]`，`head_seq` = 权威流的当前水位 |
| **重放** | 窗口内权威流**位次连续**时逐条给事件（`mode="replay"`） |
| **快照** | 客户端显式 `snapshot=true`，**或**窗口内有洞时：给当前状态读数（任务 / 复查 / 产物 + 计数），**不给"看起来像重放"的东西**（`mode="snapshot"`, `replay_available=false`, `replay_unavailable_reason="seq-gap"` / `"client-requested"`） |
| 无效游标 | `after ∉ [0, head_seq]` → 具名拒绝 `RESUME_POINT_INVALID`（服务端**不会**把无效起点当成 0） |
| 有洞却要求连续 | `require_contiguous=true` → 具名拒绝 `SEQ_GAP_DETECTED`（带 `gaps[]`） |

响应里同时给出 **三类位次读数**，宿主不必猜：

- `seq_contiguous`：窗口内权威流是否连续；
- `gaps[]`：**权威流缺掉的位次**（写丢了）；
- `omitted[]`：**这个读者看不到的位次**（B4 可见性所致，不是丢失）。

快照**不编造缺失事件**：它的边界是"当前状态"，不是"补上那段流"。要历史就去读项目面
（`GET /v1/projects/{id}/messages`，桌面用的那条只读路径）。

## 5. 版本协商（具名拒绝，不静默降级）

- 客户端**每次**声明契约版本：HTTP 头 `x-kdna-session-contract`，或查询参数 `contract=`。
- 服务端这一版只提供 `session-contract@1`。声明不匹配（含漏声明）→ 具名拒绝
  `CONTRACT_VERSION_MISMATCH`（HTTP 409），响应里带 `received` 与 `supported`。
- **为什么不静默降级**：降级会让新宿主的请求被旧语义解释，客户端以为自己拿到了这一版的断线
  语义、服务端其实按另一版发的——这是最难查的一类线上分歧。

## 6. 具名拒绝码

每一个都是"拒"，不是空对象、不是静默成功（映射单点在 `REFUSAL_HTTP`）：

| code | HTTP | 含义 |
|---|---|---|
| `PAYLOAD_INVALID` | 400 | 缺必需字段 / 成员不存在 / 写面闸门拒绝 |
| `EVENT_KIND_UNKNOWN` | 400 | 事件类型不在既有五类里 |
| `HOST_NOT_RECOGNIZED` | 400 | 宿主类型不认识 |
| `RESUME_POINT_INVALID` | 400 | 续传点不在 `[0, head_seq]` 内 |
| `SESSION_NOT_AUTHORIZED` | 403 | 读者不在这个项目里（越权不因新接口放行） |
| `SESSION_HOST_MISMATCH` | 403 | 不是会话绑定的那个成员在用这个会话发言 |
| `SESSION_NOT_FOUND` | 404 | 会话 id 不存在，或不属于这个项目 |
| `PROJECT_NOT_FOUND` | 404 | 项目不存在 |
| `CONTRACT_VERSION_MISMATCH` | 409 | 契约版本不匹配 |
| `SESSION_CLOSED` | 409 | 会话已关闭 / 已归档 |
| `SESSION_BINDING_MISMATCH` | 409 | 绑定被改 / id 被占用 |
| `PROJECT_ARCHIVED` | 409 | 项目已归档 |
| `PROJECT_PAUSED` | 409 | 项目已暂停（暂停 ≠ 归档：暂停可恢复、归档不可） |
| `SEQ_GAP_DETECTED` | 409 | 要求连续却拿到缺位次的事件流 |

## 7. 端点

路径挂在 `/v1/projects/{project_id}/sessions…`，**不是** `/v1/sessions…`：后者已经是**桌面自己的
对话会话**（`ConversationStore`，那是宿主 UI 的东西）。对象模型里会话属于一个项目、绑在一个成员
上，两条概念不共用名字，也不共用存储。

| 方法 | 路径 | 作用 |
|---|---|---|
| `POST` | `/v1/projects/{project_id}/sessions` | 建会话 |
| `GET` | `/v1/projects/{project_id}/sessions` | 列会话（只读） |
| `GET` | `/v1/projects/{project_id}/sessions/{session_id}` | 描述符（只读） |
| `POST` | `/v1/projects/{project_id}/sessions/{session_id}/messages` | 追加消息 |
| `GET` | `/v1/projects/{project_id}/sessions/{session_id}/events` | 订阅 / 续传 |
| `POST` | `/v1/projects/{project_id}/sessions/{session_id}/close` | 关闭（幂等） |
| `POST` | `/v1/projects/{project_id}/sessions/{session_id}/archive` | 归档（终态） |

**既有端点的语义一个字没改**：`GET /v1/projects/{id}/messages?viewer=…`（桌面读面）与
`GET /v1/projects/{id}/reviews` 原样保留；会话面是**新增的另一条入口**，不是它们的替代。

## 8. SDK

`sdk/python/kdna_session_client.py`（**只用标准库**，不 import 服务端任何代码）：

```python
from kdna_session_client import ProjectSessionClient, SessionRefused

host = ProjectSessionClient("http://127.0.0.1:8765", viewer=doer, host="third-party")
session = host.create(project_id, agent_id=doer, title="第 1 讲讲稿")["session"]

host.send(project_id, session, "ask", to=coord, question="封面用哪个色系？")
host.send(project_id, session, "dispatch", to=doer, title="第 1 讲讲稿",
          criteria=["每页只讲一个点"])

rows = host.resume(project_id, session, after=0)     # 按 seq 续传（缺位次即拒）
cursor = rows[-1]["seq"] if rows else 0
host.close(project_id, session, reason="这一讲收工")
```

拒绝按码分支（`SessionRefused.code`）：

```python
try:
    host.events(project_id, session, after=0)
except SessionRefused as exc:
    if exc.code == "CONTRACT_VERSION_MISMATCH":
        ...          # 宿主版本对不上：要么升级 SDK，要么部署新版服务端
```

可跑的最小用例在 `sdk/python/example_session.py`，说明在 `sdk/python/README.md`。

## 9. 与外部移动中继传输层的权威边界

一句话：**本地 KDNA Work 服务端是权威，外部中继是纯传输通道。** 详见 `docs/session-relay-boundary.md`——
中继不是状态权威、不是消息仓库、不解释内容，只负责转发端到端加密（sealed）帧。
