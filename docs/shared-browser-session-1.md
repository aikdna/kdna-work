# 共享浏览器会话 `shared-browser-session@1`（17e 引擎侧）

> 状态：**本单已交付**（引擎侧 + 一条真链路证据）。日期 2026-09-21。
> 一句话：**agent 在浏览器里干活，人看得见、能接管、能交还**——不是"agent 偷偷开一个你看不到的
> 浏览器"。实现：`kdna-work/coworker/browser/{session,cdp}.py`；
> 门：`e2e-workspace/verify_shared_browser.py`；单测：`kdna-work/tests/test_shared_browser_session.py`。
> 本文是**契约**：它同时写清**哪些是本单做了**、**哪些留给后续**。

## 1. 这个契约回答什么

人与 agent 共用**同一张浏览器页面**时，四件事必须有确定答案，而且都要能在读数里看见：

| 问题 | 答案（本契约） |
|---|---|
| "同一个浏览器"是什么意思？ | 一个浏览器进程，**两个客户端附到同一个 `targetId`**；会话用它算 `surface_id` |
| 人怎么证明自己看到的是 agent 在操作的那张？ | 人侧视图必须附到**同一个 `surface_id`**；附到别处（另开一个）→ 具名拒绝 `surface_mismatch` |
| 人接管后 agent 会不会偷偷继续？ | 不会：`human-driving` 期间 agent 的**一切**操作具名拒绝 `agent_blocked_during_human_takeover` |
| 出网与"提交表单/下单/发送"在漏斗里一样吗？ | **不一样**：打开新地址 = `egress`；改变外部世界的操作 = `external`（**必须人的批准**）|

## 2. 状态机（四态，迁移即事件）

```
                    take_over
   agent-driving ───────────────▶ human-driving
        ▲   │                        │    │
        │   │ pause          hand_back│    │ pause
   resume│   ▼                        │    ▼
        └── paused ◀──────────────────┘  paused
             （任一状态 --close--> closed）
```

- 迁移表是数据（`_TRANSITIONS`）：没在表里的迁移一律 `illegal_transition`，并记一条事件。
- 每次迁移写一条 `visibility="conclusion"` 的事件（结论面：谁在什么时候把方向盘交给了谁）。
- `take_over` **作废**该 agent 尚未批准的动作（`approval_voided_by_takeover`）：交接期间没有
  "等着就绕过审批"这条路。
- agent 不能自己 `take_over` / `hand_back` / `resume`（`agent_blocked_during_human_takeover`）。
- 人要先 `take_over` 才能驱动（`human_action_requires_takeover`），否则会和 agent 抢同一个面。

## 3. 安全边界：每一次都过**既有**漏斗

**不新造工具名，不新造权限规则。** 会话的意图表（`INTENT_POLICY`）把每个意图映射到一个
**登记表里已有的工具名**，漏斗判决由 `coworker.permissions.PermissionEngine` 给：

| 会话操作 | 既有工具名 | `risk.py` 类 | 交互模式（人在场） | 无人值守 |
|---|---|---|---|---|
| 读页面结构/文本 | `browser_snapshot` / `browser_get_text` | `read` | 放行（读不拦） | 放行 |
| （人）看视图 | ——（同一 `surface_id`） | —— | 只读同一张页面，不产生动作 | 同 |
| **打开新地址** | `browser_open_url` | **`egress`** | 放行（"人在场时读不拦"） | **进审批**（永不自动放行） |
| 点 / 填 / 选 / 上传 | `browser_click` / `browser_type` / `browser_select` / `browser_upload_file` | `external` | **必须批准** | **必须批准** |
| **提交表单 / 下单 / 发送** | `browser_click`（具名意图） | `external` | **必须批准，且只能由人批** | 同 |

三条不变量：

1. **一次操作 = 一条事件**。允许或拒绝都进同一个流（B4 的口径：请求与判决同流，审计才有对象）。
2. **没放行就不执行**。`needs_user` 的动作被**停放**（`pending_approvals()`），不落地。
3. **agent 不能自己签字**。`approve()` 只接受 `by="human"`；否则 `agent_cannot_self_approve`。

另外保留 agent 侧同一条防线：地址守卫（`web/guard.py::check_url`）在漏斗**之前**先跑一遍，
与 agent 走 `browser_open_url` 时完全同一道（纵深防御，不是主控）。被守卫拒 → `address_guard_refused`。

## 4. 具名拒绝（稳定标识，读数里看得见）

`agent_blocked_during_human_takeover` · `agent_blocked_while_paused` · `session_paused` ·
`human_action_requires_takeover` · `session_closed` · `surface_mismatch` · `illegal_transition` ·
`action_requires_approval` · `funnel_refused` · `address_guard_refused` · `unknown_intent` ·
`agent_cannot_self_approve` · `approval_voided_by_takeover` · `unknown_tool_in_funnel`

## 5. 事件流：复用 B4 的形状，不另造一套

`SessionEvent` 的字段与 `coworker.projects.models.MessageEvent` **逐字相同**（名字 / 顺序 /
默认值），由 `event_shape_matches_project_stream()` 机器比对，单测与 e2e 都断言它。
事件类型：`open` `navigate` `read` `act` `view` `take_over` `hand_back` `pause` `resume` `close`。

`SharedBrowserSession.replay()` 沿用 B4 的两步读法：按 `seq` **重放**（迁移真的走一遍状态机）
→ 折成 `{state, owner, url, executed, refused, reads, views, handoffs}` → 与 `live` 对账。

- 缺一条接管/交还事件 → 终态或 `handoffs` 计数对不上 → `match=False`。
- 两条迁移乱序（`seq` 仍连续）→ 重放时撞上一次在该状态下不合法的迁移 → `problems` 非空。

## 6. 本单**做了** / **留给后续**

**做了**

1. 单标签页共享会话：`surface_id` 是"哪一张页面"的身份，人侧必须附到同一张。
2. 真浏览器链路：真 Chromium over CDP，浏览器进程 + **两个** CDP 客户端（agent 一条、人一条）
   附到同一个 target；没有真浏览器时具名 `browser_unavailable`，并在**标注的替身**上跑同一份场景。
3. 四态机 + 事件流 + 回放对账 + 14 条具名拒绝。
4. egress 与 world-changing 两条漏斗判决（复用既有登记表与既有引擎），接管作废待批动作。

**留给后续（本单没做，别当成已交付）**

1. **多标签页同步策略**：现在一个会话 = 一张页面；开新标签页要另起会话；"同一批标签页"的
   同步语义（谁新增、谁关闭、焦点怎么跟）**没有定义、没有实现**。
2. **桌面落点（17n 外壳与信息架构）**：右栏 `BrowserView` 接线到
   `SharedBrowserSession.attach_view(surface_id)`；以及"哪个面是共享面"的入口与信息架构。
3. **跨平台差异**：macOS WKWebView / Windows WebView2 / Tauri 三处**怎么承载这个面**（本单在
   macOS 上用 Chrome for Testing 走 CDP，未在 WKWebView / WebView2 / Tauri 里验证）。
4. **人机同时操作的竞态**：本单只证"谁在驾驶"的状态互斥，没有证两个客户端**同一毫秒**点同一个
   按钮的语义（也没有做输入级互斥/抢占）。
5. **登录态**：本单跑的是全新临时 profile（无持久登录态）。"人自己登录好的浏览器"复用话题
   仍按 B5 §10.2 的 CDP 附加口径，本单未验。
6. **HTTP/WS 端点**：会话目前是进程内对象；对外端点（供 GUI/手机接同一个面）属 17o/17n 的接线面。
