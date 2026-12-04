# Work 通用工具运行时

Work 通过同一 Agent、权限系统和工具消息链执行普通任务。外部专业引擎通过标准 MCP 或已有 shell/file 工具使用。

## 配置与工具选择

MCP 的唯一执行配置是 Work state 目录的 `mcp.json`，以及明确受信任工作区中的 `.coworker/mcp.json`。同名时全局配置优先；不读取未受信任工作区的执行配置。macOS/Linux 默认 state 目录为 `~/.kdnawork/state`，测试可用 `COWORKER_STATE_DIR` 指向独立目录。基础空间（默认 `~/.kdnawork`：`state/` + 会话工作目录 `sessions/`）随 state 目录：显式设置 `COWORKER_STATE_DIR` 时基础空间就是该 state 目录本身（会话树与单拥有者锁都在其中），不设时路径逐字不变。

以下为示意配置，不会安装或启动示例命令：

```json
{
  "mcpServers": {
    "catalog": {
      "command": "catalog-mcp",
      "args": [],
      "trust": "gated",
      "include_tools": ["lookup", "apply"],
      "exclude_tools": [],
      "tool_effects": {"lookup": "read", "apply": "external"},
      "initialize_timeout": 10,
      "call_timeout": 30
    }
  }
}
```

`enabled: false` 或 `trust: blocked` 禁止连接。`include_tools` 与 `exclude_tools` 使用服务返回的原始工具名；空 include 列表不连接服务。已内置连接器还须满足当前会话选择、宿主已有工具目录与开关，配置只能进一步缩小该集合。已有会话每次调用前复核配置；变更或撤销后，旧 callable 不会借旧授权继续执行。

2026-09-24：前台持续会话（含本地主助手）在新一轮占位后、首次模型/审批前刷新 MCP 子集，不重建 engine、历史或权限对象。准备期间仍可接收 Stop；取消、账号、引擎或工作目录变化后不安装迟到菜单、不启动该轮模型。当前运行中的菜单和待恢复审批不热换来源。配置切换需要退休旧连接时，若另一运行会话仍在使用同名服务，则本轮暂不挂载该服务，待该会话完成后重试。

调用闭包同时绑定具体连接池、连接实例及配置；reload、断连、signout、关闭过渡窗和同名不同工作区均不能把旧调用改路到新连接。热刷新同源可保留临时批准；来源/schema/权限元数据变化会撤销该 MCP 工具的临时名称批准。旧持久批准只保存名字、没有来源证据，冷重建不恢复这些 MCP 名称批准，后续调用重新经过当前权限规则；普通工具与命令批准继续恢复。尚未把这套新一轮刷新推广到后台/渠道或 durable resume；子任务权限不因此扩大。确定性回归见 `tests/test_mcp_live_refresh.py`，真实模型与外部服务验收另记。

每个服务最多向模型提供 64 个工具、整个 MCP 会话菜单最多 128 个工具且 schema JSON 总计不超过 256 KiB；超出时该服务不加入菜单，并提示通过现有 include 配置缩小范围。没有新增自动搜索或另一套工具平台。服务的完整发现目录与模型菜单是两个边界：完整发现必须成功，不能把第一页或超限时收集到的部分工具当成完整目录。

工具名称采用稳定且无歧义的显示名；权限来源始终保存服务名与原始工具名。业务参数 `_remote` 不会改变调用目标。重复注册、无效 schema 和不满足 schema 的参数在执行前拒绝；schema 引用只允许当前文档内部，不下载远程 schema。

## 权限与结果

`trust: trusted` 只省略逐次审批，不把工具变为只读。副作用由宿主 `tool_effects` 或已有连接器规则决定，可为 `read`、`write_local`、`exec`、`external`；缺失或不认识的值按 `external`。服务自报 readOnly 不提供宿主授权。模式、路径与既有授权门先于省略审批，PLAN/DISCUSS 仍拒绝未知副作用。

普通子任务现有 MCP grant 保守禁用规则仍保留；修正显式来源识别不等于开放普通 spawn 的 MCP 权限。

公开搜索可以把同一阶段的关键词作为一个批次提交，最多八项。审批时展示实际发送的每条查询；项目目录授权只覆盖目录内的工作，联网继续经过现有审批。触发外部来源再确认时，两次确认有独立的记录与结果。重复提交已处理的确认会返回原回执。

MCP 文本、structuredContent 和资源 URI/名称/MIME 元数据沿现有工具消息保存。资源引用不会自动读取或下载；内联图片、音频或 blob 的 base64 以省略元数据替代。协议 `isError` 是执行错误，业务 JSON 中的 `error` 或 `passed: false` 本身不会改变工具执行状态。

宿主执行状态通过既有 `_display.tool_status` sidecar 落盘；模型看不到该 sidecar。重开会话时 GUI 投影使用宿主状态，历史缺失状态显示为 `unconfirmed`，不扫描正文判断成败，也不改写旧记录。

## 等待与历史保护

每次初始化总预算最多 10 秒，包含同名锁等待和目录发现；分页不重新计时，最多 16 页、1024 个已发现工具，重复 cursor、超限或超时均拒绝整个目录。每次调用最多 30 秒，配置可缩短。坏服务不阻止其他服务准备工具。停止或超时会停止接收该调用的结果并请求取消，不自动重试，不把远端是否仍在执行描述成已确定停止。单个调用取消不关闭共享连接；结果取回后的最后一次停止/截止检查定义包装器接受点，之后发生的停止保留已接受结果的原状态。

已退出的旧专用执行通道不再接受执行、恢复、状态改写或降级请求；相关历史记录（goal、阶段 sidecar、子任务与工作树）仅保持只读可查，历史 `FAILED` 记录不会改写为成功状态。

## 执行隔离与硬底线（阶段 0，2026-09-18）

审批与隔离是两条独立防线：审批回答"该不该做"，隔离回答"技术上能碰到什么"。本节描述当前
已实现并测试过的隔离后端、凭据边界与不可绕过硬底线。

### 后端怎么选（本地 vs 容器）

唯一选择点是 `coworker/tools/executor_policy.py`（`BackendPolicy` + `select_backend` + `build_executor`）
：

- 默认 `preferred = container`。探测到可用容器运行时（Docker 优先，Podman 同名探测）就为每个会话起一个
  **长生命周期容器**（`coworker/tools/executor_container.py`）；cwd 与已装包跨工具调用保留，结果 trailer
  协议与 `LocalExecutor` 相同。
- 交互式会话在探测不到运行时时**可以**显式退回本地执行（`allow_interactive_local_fallback`，默认开），
  退回事实写进 `BackendDecision.reason` 与会话记录，不静默。
- **无人值守（定时/事件/webhook）默认不得退回本地**：`allow_unattended_local_fallback` 默认关；探测不到
  运行时即抛 `IsolationUnavailable` 拒绝执行。要开必须同时给出 `unattended_local_justification`，否则构造
  策略时直接 `ValueError`；放行理由也带在该 justification 上。
- 接线已在 `coworker/agent.py` 与 `coworker/subagents/runner.py` 完成，对应回归测试见 `tests/test_phase0_wiring.py`。

### 容器隔离面

- 只读根文件系统 + 有界 tmpfs（`/tmp`、`$HOME`）；工作区以可配置方式 bind mount（宿主路径、容器路径、
  可写性都是参数）。
- 启动时**双向核验工作区挂载**：宿主写、容器读；容器写、宿主读。运行时没有真正共享该宿主路径时
  （colima 默认只共享 `$HOME`，`$TMPDIR` 不在共享面内）直接拒绝启动，而不是在一个空目录里"跑得挺顺"。
- CPU / 内存 / pid / 磁盘限额经全局 `[executor]` 表配置（`cpus` / `memory_mb` / `pids` / `disk_mb` /
  `disk_enforcement`，环境变量 `KDNWORK_EXECUTOR_*` 优先）并映射到
  `--cpus`/`--memory`/`--pids-limit`/`--storage-opt size=`。**2026-09-19 更正**：在此之前
  `ResourceLimits` / `NetworkPolicy` 虽然被容器 argv 消费，却**没有任何配置读取点**，
  写 `[executor] memory_mb = 2048` 会被静默忽略；现在 `policy_from_env()` 读取并**校验**这些键
  （非法值抛错而非忽略），判定依据
  `tests/test_phase0_wiring.py::test_executor_resource_and_network_config_reach_the_container`
  （断言 `--memory 2048m` 真的出现在 spawn 的 argv 里）。磁盘限额在运行时拒绝时默认拒绝启动；
  只有 `disk_enforcement="best_effort"` 才降级，并在 `session_info()` 里留下 `disk_limit_dropped=true`。
- 默认 `--network none`（`[executor].network`，配 `network_allow_destinations` /
  `network_dns_resolvers` / `network_justification`）。`NetworkPolicy.open(...)` 必须带记录理由；
  `NetworkPolicy.restricted([...])` 要求在容器内装上目的地白名单（iptables），装不上就拒绝启动，
  绝不静默放开；无目的地写 `restricted`、无理由写 `open` 都在构造策略时抛错。
- `--cap-drop ALL` + `no-new-privileges`，不挂 docker socket，容器里没有宿主家目录。

### 凭据不进执行进程

执行环境是**正白名单**：只有 `PATH`/`HOME`/`LANG`/`TERM`/`TMPDIR` 这类非凭据变量进入容器；宿主上任何名字
形如 API key / token / secret / password 的变量一律丢弃（记在 `ContainerEnvironment.dropped`），显式配置
想塞进去也会被拒绝并登记（`refused`）。宿主侧 docker CLI 只拿到"去凭据化"的宿主环境。审批绑定时只记录
**执行相关**环境变量的指纹，凭据名既不入指纹也不入审计日志。

### 动作级审批绑定

`coworker/permissions.py`：审批绑定 `cwd + 完整 argv + 相关 env 指纹 + 可执行文件真路径 + 内容 sha256`，
执行前复核一次。任一项变了（命令改一个字、同路径换成另一个可执行文件、换 cwd、改 `PATH`）即拒绝执行并给出
具体原因（`command_changed` / `executable_changed` / `cwd_changed` / `env_changed` / `expired` / `already_used`）。
执行侧入口是 `shell_tools(executor, approvals=store)`；实际引擎传入 store，独立调用不传 store 时保持既有行为。
审批单次使用，拒绝事件与放行事件都进 `ActionApprovalStore.audit_log()`。

2026-09-24 补正：同一批的批准按服务端 `ToolCall` 实例分别保存，经内部执行上下文传至核验点；
不以模型可重复的调用 ID、工具名最后一项或命令摘要选择批准。即使命令文本相同，两次批准也各有独立 token。
核验与单次消费在同一锁内完成，调用被 hook 拦截、取消或运行权限失效后其未消费批准同样退休。
旧直接 API 只有一个未消费候选时可省略 binding，多个候选具名 `ambiguous_approval` 拒绝。
回收站移动也是写操作，必须在批准核验后执行；ToolRegistry/TurnEngine 中的 shell 硬底线、受保护路径、
绑定、隔离和后台启动拒绝都返回错误状态，保留原诊断，不能因返回了 JSON 就称成功。
裸函数调用仍保留既有 `refused` 字典兼容；这不是引擎执行成功的判断方式。回归见 `tests/test_shell_call_approval.py`。

### 硬底线在哪（不可绕过）

`coworker/risk.py` 的 `HARD_FLOOR_RULES` 枚举一类灾难性动作：递归删根/家目录/顶层系统目录、fork 炸弹、
格式化或覆写裸设备、把网络内容管道进 shell、把根目录列表管道进 shell。规则是命令文本的纯函数，
**没有任何开关**（无参数、无配置项、无环境变量），并在两处独立生效：

1. `PermissionEngine.evaluate` 的放行路径统一过一道闸：任何模式（含 AUTO、allowlist、
   session allow、standing rule、risk override）都不会把这类命令判成 allowed，`Decision.hard_floor` 记录命中规则；
2. 执行边界（`LocalExecutor`/`ContainerExecutor` 的 `run`/`run_background` 与 `run_shell` 工具包装）
   在 spawn 任何进程之前无条件拒绝，返回 `refused=true` + `hard_floor=<rule>`；因此即使交互式审批被人批准，
   命令仍然执行不了（在交互式模式下仍可能出现一次询问，批准后得到硬拒绝——这是有意的双保险）。

## 常驻形态：standalone 服务与单拥有者约束（阶段 1，2026-09-18）

本节是运行手册：怎么让 Work 在没有桌面应用时继续跑，以及 state 目录为什么只能有一个拥有者。

### 三个入口

- `kdna-work-service run [--state-dir DIR] [--port 8765] [--cwd DIR]` —— 前台独立常驻；
  它清除 `COWORKER_EXIT_WITH_PARENT`/`COWORKER_PARENT_PID`，不再随任何桌面壳退出。
- `kdna-work-service install|uninstall|status|start|stop|restart|logs` —— macOS 受管服务（LaunchAgent，见下）。
- `python -m coworker.state_owner status|hold|journal` —— 不依赖服务的只读/诊断入口（`status` 不创建任何文件）。

### macOS：LaunchAgent（用户级），不是 LaunchDaemon

`install` 写 `~/Library/LaunchAgents/com.kdna.work.server.plist` 并 `launchctl bootstrap gui/<uid>`：
`RunAtLoad`（`--no-at-login` 可关）用于**登录自启**，`KeepAlive={SuccessfulExit:false, Crashed:true}` +
`ThrottleInterval=10` 用于**崩溃/`kill -9` 重启**（干净退出 0 不重启），`stop` 用 `bootout` 表示"停且不再拉起"。
日志固定在 `~/Library/Logs/kdnawork/com.kdna.work.server{,.err}.log`（launchd 只 append，不轮转）。
plist 里不放任何凭据：服务自己生成 token 并写 `<state>/service.json`（`0600`）。

选 LaunchAgent 的理由是 state 与凭据都在用户家里（`secrets.json` `0600`、token、连接器凭据）：LaunchDaemon 以
root 在未登录时运行，拿不到该用户的 home 与登录钥匙串，会读不到 state 或在 root 下再建一份。
**代价写在明面上：服务只在该用户登录期间运行。** Windows 服务与 Linux systemd（user/system）本单只给设计，
未实现。

### 单拥有者（P-state）：一个时刻只有一个进程拥有 state

`inbox.json` 是整文件 JSON + 进程内锁，`automation.db` 是 SQLite + 进程内锁，`prefs/secrets.json` 是普通
JSON —— 两个进程并存会让"先回先赢"静默失效、SQLite 直接 `database is locked`。因此：

- 服务进程启动时先取 `<state>/owner.lock`（POSIX `flock`，无 `fcntl` 时退化为带存活探测/启动标识/心跳的
  pid 文件），并把 `pid/started_at/heartbeat_at/started_clock/host/mode` 写进该文件（`0600`）。
- 取不到锁时：**standalone 明确拒绝**（退出码 3，stderr 给出持有者、state 目录与三条处置建议；
  GUI 场景下这条信息进 `<state>/logs/kdna-work-server.log`）；**GUI 启动的 sidecar** 若发现 owner 健康，
  则转为 attach 客户端（HTTP/WebSocket 原样转发、自己不打开任何 state 文件），GUI 无需改动。
- 崩溃不留死锁：`flock` 随进程死亡由内核释放；pid 文件后端用「pid 已死 / 启动标识不匹配」判陈旧。
  接管会写 `<state>/owner_lifecycle.jsonl` 的 `reclaim` 行并打印一行人话，数据文件原样保留。
- 心跳只用于诊断与兜底回收判定：**活着的 pid 不会因为心跳陈旧被自动驱逐**（它可能仍在写 state）。

## 员工对象与名册 CLI（阶段 1，2026-09-18）

员工 = 一个具名、受约束的执行身份（名字/角色/工作区/钉住模型/权限模式/工具面/渠道/routine 归属/
记忆与技能归属位/工时/预算）。**身份不授予额外权限**：每个字段要么指向已有约束，要么只是归属位。
落盘 `<state>/employees.json`（`0600`，原子替换，上一代保留为 `employees.json.bak`）。

### 用法

```bash
python -m coworker.employees list [--all] [--json]
python -m coworker.employees show <id> [--json]                       # 记录 + 解析结果
python -m coworker.employees create --name "Ops Desk" --persona ops \
    --workspace /abs/path --model ollama:qwen3.5:4b --mode interactive \
    --channel slack:C0123@ops --work-hours "mon-fri 09:00-18:00" --budget-tokens 200000
python -m coworker.employees update <id> [同上字段] [--clear model]
python -m coworker.employees archive <id>                             # 软删除，记录保留
python -m coworker.employees resolve <id> [--json]                    # 模型/模式/工具解析
python -m coworker.employees budget <id> [--json]                     # 计量 vs 声明上限（只报告）
python -m coworker.employees migrate [--dry-run] [--persona ID]…       # 物化在用 persona
python -m coworker.employees fields [--json]                          # 字段来源表
```

退出码：`0` 成功 · `2` 输入非法（逐条人话打印在 stderr）· `3` 未知员工/persona · `4` 钉住模型无法解析。
console script 同名入口：`kdna-work-employees`。

### 钉住的模型：解析顺序与"找不到"时的行为

persona 的 `recommended_models` **只是建议**（会在 `show/resolve` 里显示，永不自动生效）。真正生效的顺序：

1. 员工的 `model`（钉住）且其 provider 已配置 → 用它（`source=pinned`）；
2. 钉住但 provider 未配置：
   - `model_fallback=strict`（默认）→ **失败收口**（`resolve` 退出 4，`model=""`），**绝不悄悄换模型**；
   - `model_fallback=global_default` → 回退到全局默认模型（`prefs.json.default_model`），
     `source=pinned_fallback_global_default` 并在输出里同时显示原钉住值；
3. 未钉住 → 全局默认模型（`global_default`）；
4. 无全局默认 → 首个已连接 provider 的推荐模型（`connected_default`）；
5. 都没有 → `ok=false` + "先连接一个 provider"的人话（UI 显示连接引导）。

会话创建路径（`SessionManager.get_engine`）对钉住模型**按字面使用**：provider 没配就照旧在第一次调用时
明确失败，而不是换一个模型；只有员工显式选了 `global_default` 才回退。全局默认/连接默认属于用户自己的
配置，回退链不再二次校验它。

### 老数据怎么办

- **不需要迁移**：没有 `employees.json` 的机器，任何已知 persona id 都能解析成一个**派生默认员工**
  （`id == persona id`、`source=derived`），读取不写任何文件；老会话（无 `employee_id` 列值）原样加载。
- **可选物化**：`migrate` 为"在用的 persona"建显式员工记录，幂等、只增不改不删，且不设钉住/模式覆盖，
  因此物化前后会话行为一致（证据里有字节级"其它文件未变"对照）。员工的 `id` 可以等于 persona id —— 这正是
  "物化默认员工"的含义，此时显式记录在该 agent 名下优先于同名 persona。
- 员工侧不写会话库/自动化库：`routines` 只声明，`ScheduledTask.employee` 才是权威归属；归档是软删除。

## routine：定时/事件触发的例行工作（阶段 1，2026-09-18）

routine = 一条"什么时候做、做什么、结果投到哪"的例行工作，主体是 `ScheduledTask` + 每次触发的
`TaskRun`（`<state>/automation.db`）。执行仍走无人值守路径（隔离后端 + 审批绑定，阶段 0 语义未改）；
本节讲怎么建、怎么看、以及**试跑不是预览**。

### 建一条 routine

- **GUI/端点**：`POST /v1/automations`（`title` / `instructions` / `cron` 或 `fire_at` /
  `employee` / `event_triggers` / `deliver_inbox` / `delivery_inbox` / `notify_target`）。
  带 `employee` 时 routine 归属该员工，并按员工的钉住模型运行；`event_triggers` 形如
  `[{"source":"inbox","key":"message"}]`（`key` 可为 `"*"`）。
- **代理工具**：`create_scheduled_task`（需人工确认卡片，创建即同意其写入授权）。
- **触发方式**：时钟（`schedule`/`catchup`：cron/一次性 + 启动补跑）与入站事件（`event`，
  今天只有 `inbox` 一类：经过允许名单的渠道/私聊消息）。

### 看运行历史

```bash
python -m coworker.routines list [--employee ID] [--all] [--json]
python -m coworker.routines show <task_id> [--runs N] [--json]
python -m coworker.routines history [<task_id>] [--limit N] [--status error] \
    [--trigger schedule|catchup|event|manual|test] [--since 2026-09-18T00:00:00] [--json]
python -m coworker.routines failures [<task_id>] [--limit N] [--json]
python -m coworker.routines events [<task_id>] [--json]
python -m coworker.routines retention [--keep N] [--max-age-days D] [--json]
```

CLI 只读（`mode=ro` 打开 `automation.db`，不建表、不迁移、不抢写锁），因此可以和正在跑的常驻进程并存；
`--db` 可指向另一份快照。退出码：`0` 成功 · `2` 输入非法 · `3` 未知 routine · `4` 本机还没有
`automation.db`（CLI 不会创建它）。等价端点：`GET /v1/routines`、`GET /v1/routines/{id}`、
`GET /v1/automations/{id}/runs`。每条运行记录都带：触发方式、计划时刻、耗时、结果、错误与**失败类型**
（人话标签 + 建议）、产物、**投递记录**（每个目标一条：`delivered|failed|unwired|skipped|suppressed`）。
触发方式在历史里可辨：定时 = `schedule`/`catchup`、入站事件 = `event`（带事件 id）、人工"Run now" = `manual`、
试跑 = `test`。上一次运行还没结束时下一个计划点到来（skip-on-overlap）也会留下一条 `status=skipped`
（写明"未执行、未投递"，每个计划点至多一条，不会随 tick 刷屏）；被止损线挡下的计划点记 `status=blocked`。

历史有上限：每条 routine 保留最新 `200` 次、并丢弃 `90` 天前的运行（**每条 routine 的最新一次永不被删**，
它是该 routine 的当前状态）。上限在常驻进程启动时与 `POST /v1/routines/prune` 时执行；CLI 的
`retention` 是 dry-run 预估。

### 失败与止损线

- 每次失败都落 `status=error` + `failure_kind`（`network/auth/model_missing/model_no_access/
  provider_unavailable/rate_limit/timeout/approval/isolation/refused/crashed/provider/unknown`）+ 人话原因；
  `show`/`GET /v1/routines/{id}` 直接从"最近一次失败"给出该次运行的 id、会话 id 与处置建议。模型侧
  三类分开说：`model_missing`（模型不存在/未就绪，如本地模型没 pull）、`model_no_access`（账号无权用
  该模型）、`provider_unavailable`（provider 5xx 或压根没配置）；鉴权失败仍单独是 `auth`，
  "连不上"仍是 `network`，不与上面三者互相顶替。
- **连续 2 次无人值守失败即降级**（方案 §11 止损线）：routine 不再自己跑，之后每个到期的计划点记一条
  `status=blocked` 运行（计划点照常前移，不会卡住），并在收件箱放一条"⛔ 已停止自动运行"的通知。
- 恢复：人工确认 `POST /v1/automations/{id}/confirm`（`{"note":"…"}`）后清空失败连续计数、恢复自动运行。
  **试跑不计入失败连续计数**，也不推进计划。

### 试跑（Test run）：真实执行，不是预览

`POST /v1/automations/{id}/test-run` 用**同一套指令、同一引擎、同一隔离/审批语义、同一投递路径**真的跑一遍：
它会真的写文件、真的发消息（受该 routine 已有的常驻授权约束）。区别只有两点，且都写在数据里：

1. 运行记录标 `trigger=test` / `test_run=true`（历史里一眼可辨）；
2. 它**不推进计划**、不计入 `run_count` 与失败连续计数，也不改变 routine 自身状态。

所以"试跑"不是"预览"，界面上也不要写成预览；它是一次真实的、被标注的实验运行。

### 结果投到哪（没有渠道时如实降级）

投递目标由三处合成（去重后逐个尝试、逐条记录）：

1. **应用内收件箱**（`deliver_inbox=true` 时，默认名 `default`）——结果是唯一凭据，渠道只是传输层；
2. routine 自身的 `notify_target`（形如 `slack:T…/C…`、`telegram:123`）；
3. **员工声明的渠道**（`Employee.channels`）——`in-app` 落收件箱，`slack`/`telegram` 走对应发送器。

渠道"接线"是传输事实：没有凭据 / 网关未启动 / 目标是未知平台时，该次投递记为 `unwired` 并在记录里写明原因，
**不会**假装已投递，也不会因此丢掉收件箱那一份。`notify_on_completion=false` 且未触及止损线时，记录为
`suppressed` 并写明"未投递：notify_on_completion 已关闭"。

### 幂等：同一次计划运行不重复执行、不重复投递

- 每次运行都带 `dedupe_key`：时钟触发 = `"<task_id>@<计划时刻>"`；事件触发 =
  `"<task_id>#event:<event_id>"`；试跑/人工 = 每次唯一。
- 同一个计划时刻已有运行记录（无论成功、失败还是被回收）→ 不再执行、不再投递；崩溃重启后的 catch-up
  因此只补一次；接口重复投递同一条事件（同 `event_id`）第二次只返回已有运行。
- 投递本身也幂等：一条运行已经带投递记录就不会再投一次。

### 事件触发（没有真实渠道时怎么证明）

今天唯一的真实事件源是**入站渠道消息**（网关收下、通过允许名单后进入 `_dispatch_inbound`，用渠道消息 id
做事件 id）。没有真实渠道时用测试桩走同一条缝：

```bash
curl -X POST http://127.0.0.1:<port>/v1/routines/events \
  -H "x-kdna-work-token: $COWORKER_API_TOKEN" -H 'content-type: application/json' \
  -d '{"source":"inbox","key":"message","event_id":"stub-1","payload":{"text":"hi"}}'
```

返回 `matched` 列出被触发的 routine（`duplicate=true` 表示该事件 id 已经跑过）。`key` 用 `*` 表示"该来源的
任何事件"；未订阅的 routine 不会反应，未知来源在创建时就被拒。

## 收件箱传输层与接一个新渠道（阶段 1，2026-09-18）

收件箱（`inbox.json`）是**存储本身**：五型条目的 `pending → resolved`、先回先赢、按
`(session_id, tool_call_id)` 幂等都在这里，**任何界面都只是它的传输**。传输的决策只有一处：
`coworker/inbox_transport.py` 的 `InboxTransport`。

### 它按什么规则投（六条，全部留痕）

1. 只投 `pending` 条目（已 resolved 记 `suppressed`）；
2. `visibility=inline` 的条目不进跨会话传输（它属于在场会话的输入框）；
3. 会话所属**员工声明了远端渠道**（`Employee.channels`）时，声明就是路由表；
4. 没有声明 → 该**具名收件箱的绑定**（如 Slack 频道），即原有默认行为；
5. 没凭据/网关没起/没有注册适配器 → `unwired` + 原因，**绝不当成已投递**；
6. 同一条目对同一 `(渠道, 目标)` **只投一次**；要重投走显式重试。

员工声明只作用于"要人决定"的四型条目（approval / question / directory / plan）。`notification`
（运行结果落进收件箱的那一份）保持具名收件箱绑定：routine 投递路径自己已经把结果发到
`Employee.channels`，两边都发会让同一次运行结果在同一渠道出现两次。

**第七条规则 R7：已配对设备（手机）是同一批条目的第二个收件人。** 一个 `pending` 条目在投到
Slack 之外，还会按设备注册表**追加**投到每台 active 设备（`mobile` channel，`target` 就是
`device_id`）；两者是**并列路由，不是二选一**，同一条目在手机与 Slack 上都可见，任一端回答都走同一
个 `resolve_inbox` → `InboxStore.resolve`（先回先赢；赢家记 `resolved_by` / `resolved_via` /
`resolved_by_device`，输者留 `lost_race` 审计行）。通知（`notification`）与员工扇出一样不进 R7。
没有已配对设备时**不会**生成 mobile 路由；有设备但中继没配（`cloud_relay_ws_url` 为空）时如实记
`unwired` + 原因，并把发不出去的帧留在出站台账里（`OutboundRelay.retry()` 或
`POST /v1/inbox/{item_id}/redeliver` 是仅有的两条重投入口，二者对象不同：前者重投"帧"，后者重投
"条目投递"）。

投递结果落在条目自己的 `deliveries` 上（`GET /v1/inbox` 直接可见）：
`status ∈ {delivered, failed, unwired, suppressed}` + `reason` + `source`（哪条声明）+ `at`。
重投：`POST /v1/inbox/{item_id}/redeliver`（重跑同一套规则，追加记录、不覆盖旧记录）。

回答的归属也落在条目上：`resolved_by`（谁，平台 user id）与 `resolved_via`
（`slack` / `telegram` / `in-app`）。先回先赢不变——只有赢家写这两个字段。

### 主动观察图像（2026-09-24）

`measure(target)` 默认只在本地读取格式、尺寸和可计算的颜色，不会识字或解释画面。
`describe(target)`、图像型 `ground(query, target)` 和显式 `measure(use_vision=true)` 才会把
真实图片字节发给模型：优先使用当前会话明确指定的 `vision_model`；未指定时，仅当当前主模型
声明支持图片才使用它。每次调用读取当前 engine 的 model/provider，保留原 GuardedProvider、
运行资格、Stop 与用量归属，不新建路由或凭据，也不因指定模型失败而切换其它模型。
无可用模型或空描述分别返回 `unavailable` / `failed`，不能以空 captions 声称已观察。

路径必须位于当前会话可读目录（只读目录可观察）；相对路径跟随当前主目录，目录撤回、`..`
与 symlink 越界在调用前拒绝。其它目录沿 `request_directory`，不自动批准临时截图目录。
数据 URL 只接受图片 base64，发送前检查字节上限、实际格式与 MIME；PNG 额外检查块长度、CRC
和有界压缩流。这里不是所有格式的完整解码器或原生渲染验收。模型调用前后复核运行资格和来源，
停止或失效后不返回“观察成功”；无法收回已经发送给 provider 的字节。

主动观察不复用仅以模型名和图片摘要索引的全局 caption 缓存，防止 provider 换绑后借旧描述。
被动附件 caption 路径和它的配置语义不变；结构化 gate JSON 仍本地读取，不把 JSON 冒充图片
上传，`judge` 的既有 `use_auxiliary` 参数保留兼容但没有图片时 `aesthetic=null`。
本次不扩展员工字段、手机、KDNA、卫星或 MCP 内联图片合同。

### 接一个新渠道：最小步骤（三到六步）

1. **写适配器**：`coworker/transports/<channel>.py`，继承 `ChannelAdapter`，实现
   `async def deliver(item, target, *, buttons=()) -> DeliveryOutcome`，最后一行的 `__init__` 调
   `self.finalize()`。`target` 是**不含** `<channel>:` 前缀的平台地址，前缀由适配器自己拼。
2. **注册到策略层**：在 `SessionManager.__init__` 的 `inbox_transport` 里加一项
   `adapters={"<channel>": YourTransport(...)}`；适配器需要网关时用 `gateway_provider=lambda: self.gateway`
   取（网关是后建的、可重建）。
3. **声明可达性与投递资格**：`is_wired`（凭据/网关/连接这类**传输事实**）与 `route_gate`
   （manager 侧的路由资格，如"没有指定审批人的 Slack 工作区不投"）。任一条不满足就如实写
   `unwired`/`suppressed` + 原因。
4. **接入站事件**：入站事件仍走既有 `connectors` 网关 —— 带 `[ow:<id>]` 的回复由
   `_resolve_inbox_reply` 消费，按钮值由 `_on_interaction` 消费；两者都进 `manager.resolve_inbox`
   → `InboxStore.resolve`（先回先赢），并记录 `resolved_by`/`resolved_via`。
5. **入站准入（只有"设备/客户端直连"这类渠道需要）**：如果渠道的回答不是由平台的按钮/回复事件
   带进来的，而是自己的一层客户端帧（手机端就是这样），入口必须先过**设备或客户端权威**，再过
   **帧方向与形状**（`coworker/mobile_relay.py` 的 `check_inbound_frame`：非对象、本机自己的出站帧
   类型、内容字段名、空回答、非法 `revision` 一律按名字拒绝），每一次拒绝都要落审计行；最后才允许
   走到第 4 步的 `resolve_inbox`。**顺序固定为 权威 → 帧 → 条目状态 → 状态机**，三级都不产生授权。
6. **跑 test**：`python3 -m pytest tests/test_inbox_transport.py -q`，再跑
   `python3 tests/transport_policy_probe.py`（6/6）。

### 边界：适配器**只做传输**（红线，代码强制）

适配器只允许：渲染（标题/正文 / `[ow:<id>]` / 按钮）→ 发送 → 如实回报。它**不得**做任何
"这条该不该答""这个人有没有权""这条是不是已经处理过"的判定，也不得有自己的一套条目状态机。

- `ChannelAdapter.__setattr__` 拒绝 `permissions` / `manager` / `inbox` / `inbox_store` /
  `approver` / `authorizer` / `policy_engine` 等属性名；
- `assert_transport_only()`（`finalize()` 调用）拒绝属性**值**里有 `InboxStore`/`SessionManager`/
  `PermissionEngine`/`Approver`，或任何暴露 `resolve_inbox` / `slack_approval_owner_ids` /
  `is_allowed` / `permission_for` / `can_run` 的对象；
- `tests/test_inbox_transport.py` 会扫描 `coworker/transports/*.py`，出现权限判定调用即判失败。

渠道特有的"谁能批"（如 Slack 审批人）必须写在 manager 里（`_inbox_route_gate` 管"能不能投"，
`_slack_actor_owns_item` 管"谁能不能答"），**不能**写回适配器；条目状态的唯一出口永远是
`InboxStore.resolve`。带选项的问题（`ask_user` 的 options / 分组表单）与 approval/directory/plan
一样只有指定的审批人能在渠道上回答；自由文本问题仍对 allowlist 开放（可见降级路径），
且任何条目都能在应用内回答。
