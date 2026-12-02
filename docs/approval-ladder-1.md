# 授权阶梯 —— 一次批准 → 常设规则 → 白名单

> 阶段 **17k / 施工单 B8-A**。契约坐标：`coworker.approval.ladder`（代码）·
> `e2e-workspace/verify_approval_ladder.py`（证据）。
> 权威风险定义**只读引用** `coworker/risk.py`（五类：`read` / `egress` / `write_local` /
> `exec` / `external`）——本文件不重定义风险，只定义"哪些能升格、升到哪一级"。

## 一、为什么要有阶梯

越权动作（出网 / 写工作区外 / 执行 / 不可逆）**本来就已经**一律走审批漏斗（B4/B7 验过）。
缺的不是闸门，而是**阶梯**：人批准一次之后，系统应当能把"这一类、这一个目的地"的批准
**升格**成常设规则，再升格成白名单——而不是每次都点一遍。

关键约束是**"少点一次"不能变成"没人看得见"**：阶梯上的每一级都必须**可见、可撤销、可回放**，
而且**不许放宽"不可逆"这一类**。

## 二、三级的确定语义

| 级别 | 语义 | 绑什么 | 边界 | 用完/到点之后 |
|---|---|---|---|---|
| `once` | **一次批准，用完即消** | 那一次**具体动作**（命令文本 + argv + cwd + 执行相关环境 + 可执行文件的 realpath 与内容哈希——沿用既有 `ActionApprovalStore` 的绑定） | 无 | 验证一次即退休 |
| `standing` | **常设规则** | **一个具名目标**（这个域名 / 这个连接器目的地 / 这个目录） | **必须**带有效期**或**次数上限（默认 30 天 / 100 次，先量再调） | 到期或用满 → **自动回到审批** |
| `allowlist` | **白名单** | 同样是**一个具名目标** | **长期**（默认没有期限），但**仍然是一条在册、可见、可撤销的条目** | 只有撤销才失效 |

三级的关系是**单调升格**（`once` ⊆ `standing` ⊆ `allowlist`），没有横跳。

### "具名目标"的判据（`check_binding`）

常设规则与白名单**必须绑一个具名目标**。下面这些**不是**具名目标，一律拒绝：

| 输入 | 判定 | 原因 |
|---|---|---|
| `*` / `*.example.test` / `https://*.example.test/x` | ✗ | `wildcard_target`：通配/glob |
| `example.test` / `api.example.test` | ✗ | `bare_domain_target`：这是"这一类目的地"，不是"这一个目的地" |
| `""` | ✗ | `empty_target` |
| `https://example.test/one` | ✓ | 具名地址 |
| `to:ops@example.test` | ✓ | 具名句柄 |
| `/Users/x/proj/out` | ✓ | 具名路径 |

## 三、哪些类**永不可升格**（硬边界，判据在代码里）

这就是那句"施工单要求写清哪些类永不可升格，并给判据"的答案。**判据是代码常量
`approval.ladder.MAX_RUNG`**，不是这段散文——`scripts/check_project_contract.py` 会核它的键与
`risk.py` 的五类**逐个相等**（少一类 = 有一类没人想过），并当场验一条"不可逆类升格被读绝"。

| 风险类 / 动作类别 | 最高一级 | 为什么 |
|---|---|---|
| `exec`（跑命令） | **`once`** | 同一条命令换个参数就是另一回事——用目标名圈不住它。升格等于把"审批"换成"前缀匹配"。既有实现本来就是这条口径：`permissions.standing_rule_candidate` 只对 `external` 产生候选，`connectors.tool_defs.TARGET_ARGS` 从不登记命令类工具 |
| `write_local`（改本机文件） | **`once`** | 同上：路径能绑，**改动本身**绑不住 |
| `read` | 不适用 | 纯读不经审批，阶梯与它无关（表里也封顶在 `once`，避免误读成"能进白名单"） |
| `external`（连接器目的地） | `allowlist` | 目的地**由宿主配置固定**，人可以事先枚举 → 具名目标有意义 |
| `egress`（URL/查询由模型在调用时选） | `allowlist` | 单次目的地可以被具名（"这一个地址"），所以能绑；不可枚举的部分由"必须具名"这条挡住 |
| `action_class="irreversible"`（删除/覆盖） | **不进阶梯** | 直接读绝：`never_promotable_irreversible`。它的后果不能被一个目标名圈住，每一次都必须单独由人批 |

另外两条"降级为拒绝"的判据：升格**必须记下谁批的**（`no_approver`）与**依据是什么**
（`no_evidence`）；`standing` 必须带期限或次数（`no_expiry_or_use_cap`）。

## 四、升格是**显式事件**

升格不是"改了一个字段"，而是**一条可回放的事件**：谁、什么时候、把哪一级升到哪一级、
依据是什么。事件形状（`LadderEvent`）与 `projects.models.MessageEvent` **字段逐个相同**
（名字 + 顺序 + 默认值），由 `ladder_event_shape_matches_project_stream()` 机器比对；
`LadderStore.replay()` 沿用 B4/B7 的两步读法（按 `seq` 重放 → 与现状对账）。

顺序判据（负向对照④打的就是它）：`standing` / `allowlist` **之前必须有一次 `once`**——
**先批一次，才谈得上把它升格**。没有先例 → `no_once_precedent`；升格一条不存在的一次批准
留痕 → 同样拒绝。

事件落在 `<state-dir>/approval/ladder.json`（与规则**同一个文件**）。它属于这台机器的
授权状态，不属于某个项目——同一个员工可能在几个项目里都用同一条常设规则；项目事件流里
另外留一条 `refs.approval_ladder` 的引用事件，读的时候两处对得上。

## 五、撤销必须真生效

撤销 = 一条 `revoke` 事件 + 规则条目的 `revoked_at` / `revoked_by` / `revoke_reason`。
生效的判据不是"写了一句支持撤销"，而是**下一次同类动作的读数**：

```
升格之后   engine.evaluate(tool, {target})  →  allowed=True,  rung=standing
撤销之后   engine.evaluate(tool, {target})  →  allowed=False, needs_user=True,
                                              reason="requires approval"
```

（`verify_approval_ladder.py` §3 打的就是这一对读数，另外 `state()['counts']['active']`
必须归零。）

## 六、可见性：只读一份

`LadderStore.state()` 就是"当前有哪些常设规则/白名单、谁批的、什么时候到期"的**唯一**读数：

```json
{"revision": "…16位指纹…",
 "counts": {"rules": 1, "active": 1, "standing": 0, "allowlist": 1, "revoked": 0},
 "active": [{"id": "r-…", "rung": "allowlist", "tool": "…", "target": "…",
             "approved_by": "user", "expires_at": null, "status": "active", "uses": 1}],
 "never_promotable": {"risk_classes": ["exec", "read", "write_local"],
                      "action_classes": ["irreversible"]},
 "replay": {"match": true, "seq_contiguous": true}}
```

作战图（B5 同源原则）读这里，**不另算一份**；`revision` 是"这份读数对应哪一版"的坐标。

## 七、接进漏斗的位置（为什么不能绕过）

阶梯接在 `PermissionEngine._decide` 的**最后一格**（`approval_resolver`），只能把
"requires approval" 变宽松。它**碰不到**任何一处已有的拒绝：

| 已有的门 | 位置 | 为什么阶梯碰不到 |
|---|---|---|
| 硬底线（`hard_floor_rule`） | `evaluate` 最外层 | 终局拒绝，任何配置/审批都解不开 |
| 受保护路径（`.git` / `.agents` / `.codex`） | `evaluate` 最外层 | 同上 |
| 只读模式（discuss / plan） | `_decide` 更早 | 已在阶梯之前返回 |
| 无人值守 + `egress` | `evaluate` 的 allow 之后 | 把 allow 改成 ask，只会更严 |
| 路径越界 / 连接器白名单 / 会话·任务规则 | `_decide` 更早 | 次序在阶梯之前 |

再加一条**结构上的**保险：`LadderStore.match()` 只认 `external` / `egress`
（读的是 `MAX_RUNG` 同一份表）。即便有人手工往 `ladder.json` 里塞一条 `run_shell` 的
白名单，引擎也不会放行——这一点有负向对照⑥的原始读数。

## 八、未验范围

- 跨重启的**并发**写（`ladder.json` 是原子写 + 0600，但单进程单写者假设没变）；
- 真 GUI 上的升格/撤销交互（本单只做能力面与读数）；
- 与移动端 / 渠道侧的审批卡片联动（那在别的单里）；
- `standing` 的默认 30 天 / 100 次是**先给的旋钮**，不是量出来的结论。
