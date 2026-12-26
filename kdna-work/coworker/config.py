"""Configuration — layered TOML: built-in defaults < global < per-workspace.

Global:    <state-dir>/config.toml   (see `secrets.state_dir`; platform-native)
Workspace: <workspace>/.coworker/config.toml   (overrides global)

Workspace command allowances apply only after the user trusts that exact canonical
workspace path. Other permission grants remain global-only.
"""

from __future__ import annotations

try:
    import tomllib  # stdlib since 3.11
except ModuleNotFoundError:  # 3.10, the floor requires-python declares
    import tomli as tomllib  # type: ignore[no-redef]
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Optional

from .secrets import state_dir

# Commands auto-run WITHOUT an approval prompt. There is no generally safe executable:
# nominally read-only programs can read secrets outside the workspace, expand environment
# variables, load project-controlled config/plugins, or execute helpers (for example
# `find -exec` and pytest collection). Keep the built-in list empty. A user may explicitly
# opt into command prefixes in their user-owned global config, accepting that authority.
DEFAULT_ALLOWED_COMMANDS: list[str] = []

#: Accepted values for ``Config.web_search_provider`` (``"auto"`` chooses between keyless
#: domestic/international fallback providers once wired; ``"duckduckgo"`` remains the
#: transitional default until B4 merges).
VALID_WEB_SEARCH_PROVIDERS: tuple[str, ...] = ("auto", "duckduckgo", "bing", "tavily", "brave")


@dataclass(frozen=True)
class ForgeConfig:
    """Global-only ``[forge]`` table for private local forging isolation.

    When ``forge_privacy_lock`` is True (default), private forging sessions
    (``PRIVACY_NAMESPACES`` materials, password-protected ``.kdna`` assets, or
    sessions/inputs marked for private local forging) MUST route strictly to a
    local ``ollama:*`` ``forge_model`` with ``allow_fallback=False`` (zero silent
    cloud egress or fallback). Global-only so workspace configs cannot weaken it.
    """

    forge_model: str = ""
    forge_privacy_lock: bool = True


@dataclass
class Config:
    # "" = no model preloaded (narrative-baseline §6.2): the manager
    # resolves from prefs/connected providers and the UI shows connect
    # guidance until then. Never present an unconfigured model as live.
    model: str = ""
    # Optional single-hop failover model (e.g. "anthropic:claude-sonnet-4-6" or
    # "ollama:llama3.3") used ONLY when the primary provider raises a transient
    # network, timeout, 429 rate-limit, or 5xx error. Auth (401/403) and invalid
    # request (400) errors never trigger failover. Global-only.
    fallback_model: Optional[str] = None
    # Optional model for passive image caption fallback. Empty disables that fallback;
    # explicit perception observations may still use the vision-capable main model.
    # When the active model has no vision, image attachments (and rasterized PDF
    # pages) are described by this model and injected as text instead of a dead
    # placeholder. Routed through the same provider prefixing as `model`
    # (e.g. `ollama:qwen3.5:4b` for a local model, or an OpenAI-compat id).
    vision_model: str = ""
    #: **小模型分工（主攻表第 5 条 · 第 168 件）**：**边角活**（不碰主链判断的那几类：会话标题／
    #: 命名／格式整理——今天用到它的只有**会话标题**那一条）**交给这一个模型**。
    #: **`""` ＝ 关（默认）** ⇒ **边角活仍旧走主模型，行为逐字与今天相同**；配了就按
    #: **与 `model` 同一套 provider 前缀**路由（例如 `ollama:qwen3.5:4b` 这个本地档 ——
    #: 本机 `local_tier.recommend()` 实测 **fits**：`qwen3.5:4b` Q4_K_M／3.2 GB／16 GB RAM／11.7 GB 空闲）。
    #: **⛔ 主链模型与判据一律不动**（主模型还是 `model`）；**边角活是"不碰判断"的那类**，
    #: 分出去**不许**改变任何判断结果。**失败必须明确**：边角模型不可用／超时／返回垃圾
    #: ⇒ **回落主模型**（同一次调用里显式回落一次），**⛔ 不许静默降质**。
    #: **一键关**：把这一格清空（`small_model = ""`）⇒ **逐字回到今天**。
    small_model: str = ""
    #: Lead/Worker dual-model automatic routing (Wave E · Pillar E2).
    #: Default False so existing single-model behavior stays byte-identical.
    dual_model_routing: bool = False
    #: Optional explicit Lead model override (empty = session primary `model`).
    lead_model: str = ""
    #: Optional Worker model for intermediate read-only/retrieval steps (empty = inactive).
    worker_model: str = ""
    #: Optional dedicated local Ollama model for private KDNA forging (global-only `[forge]`).
    forge_model: str = ""
    #: Fail-closed local-only lock for private forging inputs (global-only `[forge]`).
    forge_privacy_lock: bool = True
    #: Unified on-demand capability/judgment discovery gateway tools
    #: (`search_capabilities` + `describe_capability`, outside the 97-tool pool).
    #: Default False so `eager`/`codemode` outbound tool tables stay byte-identical.
    capability_gateway: bool = False
    mode: str = "interactive"
    max_iterations: int = 150
    #: **一件活的总尝试轮数兜底（第 60 回合；第 62 回合按真实长活重新校准）**：挂在**同一个循环计数器**上
    #: （`max_iterations` 用的那一个），比它小 ⇒ **谁先到＝它先到**。
    #: **K＝40**：第 60 回合先定 20（依据只有那 7 条小基准）；第 62 回合拿一条**真实长活**
    #: （多文件产出＋测试＋跑通）实测——20 轮被 K 掐断、而那条活**还没跑完** ⇒ **20 太紧** ⇒ 抬到 40。
    #: 要调就调这里（**只认用户档**：仓库配置不许把它调宽）；停下后可**继续**（再给一轮预算）。
    attempt_round_limit: int = 40
    #: **subagent 并发硬上限**（第 71 回合）：**同时在跑的子引擎数**不超过这个数，超出的**排队**。
    #: **默认 6 ＝ 先定值**（不是测出来的最优）：2–3 个正当子代理照跑并保持并发，而"一次派生几十个"
    #: 必须被机器拦住（改前：`spawn_many` 全量 `asyncio.gather`、schema 无 `maxItems`、只有每孩子各自的
    #: tool-call 预算 ⇒ 同时跑几十个）。**只认用户档**（仓库配置不许把它调宽，与 `attempt_round_limit` 同规）；
    #: 环境变量 `COWORKER_SUBAGENT_MAX_CONCURRENCY` 优先。改小＝更省，改大＝更冲（用户自己的机器）。
    subagent_max_concurrency: int = 6
    #: **工具装载档（W32 · 第 86 回合落码；第 181 件把默认翻成 `codemode`）**：`eager`（全量工具表进
    #: prompt）或 **`codemode`（常驻 5 ＋ 目录按 1,000-token 预算轮转挑完整签名 ＋ 永远可调的
    #: `search_tools`）**。**翻的读数（第 178／179／180 件，四格硬门全过）**：① **每轮省 12,482 tokens**
    #: （真发表 **95 件 ≈15,311 → 14 件 ≈2,829**）；② **冷门工具仍取得到并真执行**（`C-COLD-1`：
    #: `search_tools("save_skill") → save_skill(name=course-outline, ok)`）；③ **池 95 件一件不丢**；
    #: ④ **整批两趟：剔 T7 `14/14×2`＝基线、含 T7 `15/15×2`**，**tokens `1,052,269／1,004,601 →
    #: 376,158／383,815`（≈−63%）**、**墙钟 141/122 s → 99/102 s**。**⛔ 一件工具都没删**
    #: （瘦身＝改"这一次发哪几张"）。**一键关**：`tool_loading = "eager"` ⇒ **逐字回到翻之前**。
    #: **R4（第 184 件）：目录预算 2,000 → 1,000**（`tools/tool_directory.py:31`）——读数：每轮工具表
    #: `2,829 → 1,825 tokens`（**−1,004**）；**批内真用过、需 search 的工具集不变（6 件）**；
    #: `C-COLD-1` 仍 **1/1**（`search_tools → save_skill(ok)`）；**整批两趟不降**（`15/15×2`／`剔 T7
    #: 14/14×2`），tokens `759,973 → 689,172`（**−9.3%**）。**一键关**：`DEFAULT_DIRECTORY_BUDGET_TOKENS = 2_000`。
    tool_loading: str = "codemode"
    #: **工具结果外溢（W33 · 第 94 回合）**：`False`（**默认＝今天的行为**：工具结果原样进上下文）。
    #: 打开后：单条结果超过 `tools/spill.py: TOOL_OUTPUT_MAX_CHARS`（预登记 2,000）⇒ **落盘**，
    #: 进上下文的只有"定位符＋取回指引"；模型可用 `read_tool_output` 按定位符**逐字取回**。
    #: **落盘失败 ⇒ 原样返回原文**（fail-safe）。**默认关**是刻意的：这是一次产品行为变更，
    #: 要先用读数证明它值（对照读数见 `bench/harness-parity/README.md`）。**要翻默认先报指挥。**
    tool_output_spill: bool = True
    #: **W36 · 一轮之内的资源型硬闸**（第 95 回合落码、**第 100 回合翻"宽松档"默认开**）。
    #: 与既有三层"有没有进展"型停手（同目标／无进展／总尝试轮数）**并列**，不替代它们。
    #: **改前（第 95–99 回合）**：四项全 `0` ＝ **全关**。
    #: **改后（第 100 回合起）**：**宽松档默认开** —— 步数 **100**（L1 用 20 步、当年 K＝20 在 25 步误杀 ⇒ 5× 余量）、
    #: 墙钟 **3600 s**（L1 59.1 s ⇒ ≈60×）、连续格式错误 **3**（"卡住"信号，不属资源）、
    #: 成本 **$3.0**（抄 mini-swe-agent；**未配价目表时惰性**）。**0 仍是"这条闸关"**。
    #: **一键关**：`turn_limits_enabled = false`（下面那个开关）⇒ **四条一起关**，不用逐条改 0。
    turn_cost_limit_usd: float = 3.0
    #: 会话级跨轮累计美元成本上限（`0.0` = 关；默认 `$10.0`，配合内置参考价表生效）。
    session_cost_limit_usd: float = 10.0
    #: 未命中价目表时的单轮保守总 token 兜底熔断上限（`0` = 关；默认 400,000 tokens）。
    turn_token_limit: int = 400_000
    turn_wall_time_limit_seconds: float = 3600.0
    turn_step_limit: int = 100
    max_consecutive_format_errors: int = 3
    #: **一键关（第 100 回合）**：`False` ⇒ 四条闸**一起关**（等价于"改前"的行为）；**默认 `True`（宽松档开着）**。
    turn_limits_enabled: bool = True
    #: **不健康时自动收紧（第 100 回合）**：`True` ⇒ 被闸停住后把上限**收一档**（×0.5，带下限）
    #: 并**留痕**（审计 `turn_limits_tightened` ＋ 退出记录里的 `tightened`）。**默认 `False`**（提案：先观察再开）。
    turn_limits_autotighten: bool = False
    #: **每步落盘**（W36）：把一轮里每一步写成 JSONL（可回放）。**默认关**。
    step_trace: bool = False
    #: **截断层（W33 补半件 · 第 109 回合落码；第 159 件把默认翻成"开"）**：
    #: 在 W33 那层"单条 2,000 字符"**之外**再加一层**兜底**：**超过 `2,000 行` 或 `50KB`** 的结果
    #: ⇒ 上下文里**只留开头 `200` 行** ＋ **全文落盘**（定位符 ＋ 取回指引），**保留 7 天**
    #: （过期由 `purge_expired()` 清）。**纯省**：撞到才截，**短的绝不动**。
    #: **一键关**：`truncate_layer = false`（与 W36／W42 那两处同风格）⇒ **逐字回到第 109 件之前的行为**
    #: （长的照旧只走 W33 那层"整条换 locator"）——**翻默认不等于删能力**。
    truncate_layer: bool = True
    #: **编辑可靠性（W42 · 第 108 回合）**：**第 131 件把默认翻成"开"**（15 条开／关各两趟：剔 T7
    #: **开 12/14×2 ＝ 关 12/14×2 不降**；红线三条全过；开档两趟零 `blocked_on_approval`）。
    #: **开着**：**没读过就写被拒**（**拒绝是一条"可自恢复的错误"回给模型，不出卡**——W42b 第 128 件）／
    #: **读过之后盘上被外部改动 ⇒ 写被拒**（逐字文案见 `coworker/tools/edit_guard.py`），**同一路径的写串行**；
    #: **新路径（文件还不存在）不要求先读**（第 126 件）。**一键关**：工作区 `.coworker/config.toml` 里
    #: 写 `edit_guard = false`（与 W36 那处同风格；**关掉后行为回到第 108 件之前**）。
    edit_guard: bool = True
    #: **输出上限（W41 · 第 105 回合）**：`0`（**默认＝今天的行为：不显式发**，由供应商定）
    #: ／`>0` ⇒ **显式发 `max_tokens`**（**夹在 [1,024, 64,000]**，见 `coworker/call_params.py`）。
    #: 起点参照外部的 `min(output, 32000)`；**默认 0 是刻意的**：先量出"我们实际发的是什么"再决定要不要钉。
    model_max_tokens: int = 0
    #: **推理强度档位（W41）**：`""`（**默认＝今天：不显式发**）／`minimal|low|medium|high`
    #: ——**只在 provider 能力表说支持时才发**（`call_params.REASONING_BY_FAMILY`）。
    model_reasoning_effort: str = ""
    #: **稳定前缀（W40 · 默认开）**：`True` ⇒ 工具表按 **`function.name` 字母序**规范化，
    #: 提高跨厂商 prompt-cache 命中率且不删减任何工具；`stable_prefix = false` 可一键切回注册顺序。
    stable_prefix: bool = True
    #: **兄弟消息（W39① · 第 103 回合）**：`False`（**默认关**）⇒ 子代理之间**没有直达通道**
    #: （与今天逐字相同：只能把最终 report 交回**父**）。打开后，**同一批**的两个兄弟可以互发
    #: **短消息**（≤500 字符），投递走**既有 steering 通路**、发送走**既有授权链**；
    #: **父只旁观／审计，不转发**。**要开先报指挥。**
    sibling_messages: bool = False
    #: **注入预算与优先级（W37 · 第 102 回合）**：`False`（**默认关**）⇒ 注入类内容
    #: （工作区指令／判断资产／记忆条目／会话引用）**按装配顺序**拼（与今天逐字相同）。
    #: 打开后走**硬预算**（总量 25,600 字节；单条"前 200 行或 25,600 字节先到先截"）＋
    #: **优先级丢弃（广的先丢、最具体的最后才截）**。**要开先报指挥。**
    inject_budget: bool = True
    #: **符号级地图（W38 下半 · 第 101 回合）**：`False`（**默认关**）⇒ 代码类回合的
    #: `<system-context>` 里**不带**地图；打开后带**有界预算的符号地图**（起点 1024 token、
    #: 这一轮带过文件 ⇒ ×4），**每轮报 token**（地图正文自带 `(map ≈ N tokens)`）。
    #: **纯对话回合不带**（只看 `agent.family == "code"`）。**要开先报指挥。**
    symbol_map: bool = False
    #: **编辑后诊断块（W38 第一步 · 第 99 回合落码；第 165 件把默认翻成"开"）**：
    #: **默认开** —— **编辑类工具的结果**后面附一段"只报 error／每文件 ≤20／单文件作用域／
    #: 超时即放弃"的诊断块（**不是一件新工具**：工具池仍 94 件；块自带 token 数）。
    #: **翻的理由（读数，第 165 件）**：① **干净路径成本 0**——**无错就不加一个字节**
    #: （两臂 provider 内容**逐字相同**）；② **有错编辑**才附块（**≈39 tokens**，比"模型自己跑一次
    #: `py_compile`"的 **51 tokens ＋ 1 步**更便宜）；③ **发现时机从"之后"提前到"当轮"**——
    #: 今天改坏一个 `.py`，**模型眼前一条错都没有**；④ 每条 `.py` 编辑多一次 `py_compile`
    #: 子进程（实测 **≈27 ms**，超时 5 s 即放弃，**不许挂住回合**）。
    #: **覆盖边界（如实）**：只 `.py`／只**语法级**（`py_compile`）／单文件／≤20 条；
    #: 类型级与 TS **不在本档**（记 `not_run`）。**一键关**：`edit_diagnostics = false`
    #: ⇒ **逐字回到第 99 件之前**（工具结果一个字节都不加）——**翻默认不等于删能力**。
    edit_diagnostics: bool = True
    #: **项目级检查（第 203 件 · 默认关）**：与 `edit_diagnostics` **正交**的第二个开关。
    #: 打开后，**编辑类工具**改过文件之后，除了原来那条"单文件语法块"，**再跑一次工作区里"现成的自检入口"**
    #: （按固定优先级：`pytest.ini`／`tests/` ⇒ `python -m pytest -x -q`；`package.json.test` ⇒ `npm test`；
    #: `tsconfig.json` ⇒ `tsc --noEmit`；**都没有 ⇒ 什么都不跑**），**只回喂失败行 ≤20**。
    #: **三条硬上限**：**每轮最多一次**／**墙钟 20 s 超时即放弃**／**只回失败行 ≤20**；**成功 ⇒ 不加一个字节**。
    #: **一键关**：`edit_diagnostics_project_check = False`（默认）⇒ **逐字回今天**。
    edit_diagnostics_project_check: bool = False
    #: **shell 推进信号（候选 C5 · 第 187 件落码，⛔ 默认关）**：`False` ⇒ **今天行为逐字不变**
    #: （`_is_progress` 只认"成功的写入"，`engine.py:211`；**阈值一个常数都没动**）。
    #: 打开后，**`run_shell` 的一次调用**在满足下面任一条时**也算推进**（⇒ 那条"同工具连击"的链条清零）：
    #: **(S1)** 这次调用**让工作区的字节指纹变了**（新增／删除／内容变化；**排除** `.git/`／`.coworker/`／
    #: `__pycache__/`／`*.pyc`／`*.pyo` —— **非工作区产出，不许拿它们把"烧"读成"推进"**）；
    #: **(S2)** 同一个 `(工具, 目标)` **由失败转为成功**（"从未见到成功的转变"）。
    #: **判据来源（第 187 件实测）**：`date` 那种"输出每次都新"**不算**（工作区一个字节没动）；
    #: T4 那种"重跑同一条失败的测试"**不算**（`.kdna`／`__pycache__` 之外零字节变化）。
    #: **一键关**：`shell_progress_signal = false` ⇒ 逐字回今天。**默认关的理由（如实）**：
    #: **189 份产物／4,299 条轨迹里，非写入连击 ≥20 的只有 2 次，且两次都是 T4 的"烧"**
    #: （规则本该抓的正是它）⇒ **"误切合法长探测"这件事今天没有观测到** ⇒ **翻默认另发件**。
    shell_progress_signal: bool = False
    allowed_commands: list[str] = field(
        default_factory=lambda: list(DEFAULT_ALLOWED_COMMANDS)
    )
    #: **受限执行档（候选 C1 · 第 173 件）**：`False`（**默认关**） ⇒ **今天行为逐字不变**。
    #: 打开后：**命令真跑在受限档（OS 沙箱）里**时，**只读类的一小撮命令**（表在
    #: `coworker/sandbox_auto.py: AUTO_RUN_PREFIXES`，**argv 精确前缀** ＋ **不许有任何 shell
    #: 操作符**）**免掉那一次逐条审批** —— 因为**边界已由沙箱兜住**（`deny default`／默认无网／
    #: 可写＝权限引擎的根）。**⛔ 它不改弱任何既有语义**：硬底线／受保护路径／**外发永远单独问
    #: （红线①）**／无人值守漏斗都在更外层；**不在受限档里 ⇒ 整档不生效**。
    #: **一键关**：`sandbox_auto_run = false` ⇒ **逐字回到今天**。
    #: **只认用户档**（与 `allowed_commands` 同规：仓库配置不许给自己安排"免问"）。
    sandbox_auto_run: bool = False
    #: **第二档：受限档内的"工作区内写"（候选 C1 · 第 174 件）**：`False`（**默认关**）。
    #: 打开后**在第一档（只读）之上**再加一类：**`mkdir`／`cp`／`mv`／`touch`**，
    #: 前提是 **在受限档里** ＋ **命令无任何 shell 操作符** ＋ **每个非开关参数都解析在工作区内**
    #: （含通配一律不放）。**删除（`rm`）／改权限（`chmod`）／软链（`ln`）／就地覆写** **一律不进**
    #: （逐条理由在 `coworker/sandbox_auto.py: AUTO_RUN_WRITE_EXCLUDED`）——**删除仍走它既有的升级路径**。
    #: **一键关**：`sandbox_auto_write = false` ⇒ 回到第一档（只读）／再关第一档 ⇒ 逐字回到今天。
    sandbox_auto_write: bool = False
    #: **「同类覆盖」档（W21 第三句 · 第 221 件）**：`False`（**默认关**） ⇒ **今天行为逐字不变**
    #: （同一条执行命令照旧要卡）。打开后：**人点过「始终允许此命令」的那条执行命令**按
    #: **"同类"记一笔**（键＝（工具, 风险类, 命令/参数形状），判据在 `coworker/same_class_exec.py`），
    #: **同任务里再来一条同类执行命令不再出卡** —— 这是 Owner 的"执行＝逐条，但同任务内可**一次
    #: 授权覆盖同类**"那一句的**后端**接法（⛔ 不改任何卡面／文案）。
    #: **⛔ 硬排除（记与判两侧都排）**：**外发永远逐条**（红线①）／**删除**／**改项目结构**／
    #: **解密与凭据 fail closed**／能变成任意命令的外壳与解释器／含 shell 操作符的命令／硬底线命令。
    #: **一键关**：`same_class_exec = false` ⇒ **逐字回到今天**。
    #: **只认用户档**（与 `allowed_commands`／`sandbox_auto_*` 同规：仓库配置不许给自己安排"免问"）。
    same_class_exec: bool = False
    #: **C2 · 上下文侧 prune（旧工具输出清理）**：**默认开（`True`）**。
    #: 打开后：**出站历史里"旧工具输出"的正文换成一行占位**（`PRUNE_MINIMUM = 20_000` 以上才开始，
    #: 留最近 `PRUNE_PROTECT = 40_000` 那一段）——**只清旧 tool 输出、不删消息**（**消息条数不变**、
    #: 被清处有占位、**原件仍在会话记录里**）。**受保护工具一条都不清**（`:data:`context_prune.PROTECTED_TOOLS`
    #: ＝外部登记的 `("skill",)` ＋ **我们自己的判断资产那几件**）。
    #: **判定源＝provider 真 usage**（`_last_context_tokens` 且来源 `provider`）——拿不到就**一律不清**。
    #: **一键关**：`context_prune = false` ⇒ 关闭旧工具输出剪枝。
    context_prune: bool = True
    #: Optional global-only autonomy profile ("standard" default vs "workspace_safe").
    #: Defaults to "standard" so existing config defaults remain byte-identical.
    workspace_safe_profile: str = "standard"
    # In "custom" permission mode, these tools are auto-approved (e.g. file edits)
    # while everything else still asks.
    auto_allow: list[str] = field(default_factory=list)
    #: **审批三档（W21 · 第 57 回合）**：`""`＝**不启用**（＝今天的语义：一问一答）；
    #: `conservative`／`default`／`relaxed` 三选一。语义与优先级链在 `coworker/permission_tiers.py`。
    #: **默认留空**是刻意的：Owner 的"默认档（推荐）"是**产品默认行为的切换**，会改变今天
    #: "写要问一次"的行为（影响面见 WORKLOG 第 57 件）；本单把语义与通道落好，**开不开是下一步**。
    permission_tier: str = ""
    #: 下位档位的覆盖（只能**收紧**）：键形如 `project:<id>`／`employee:<id>`／`automation`。
    #: 写错了（比用户档松）会在算有效档时**被拒**（稳定 code），不会静默夹紧。
    permission_tier_overrides: dict[str, str] = field(default_factory=dict)
    host: str = "127.0.0.1"
    port: int = 8765
    # Web search provider: "auto" (keyless domestic/international fallback default) | "duckduckgo" | "bing" | "tavily" | "brave" (need a key).
    web_search_provider: str = "auto"
    # Optional self-hosted relay WebSocket endpoint (Slack/GitHub inbound). Empty = relay
    # disabled (manual Socket Mode still works); only a deployment that runs its
    # own relay sets this.
    cloud_relay_ws_url: str = ""
    # The MOBILE relay's endpoint. Deliberately a separate field from
    # `cloud_relay_ws_url`: the mobile relay uses its own operator-provisioned
    # identity. Empty = the mobile relay channel is unwired by default.
    mobile_relay_ws_url: str = ""


_FIELDS = {
    "model",
    "fallback_model",
    "vision_model",
    "small_model",
    "dual_model_routing",
    "lead_model",
    "worker_model",
    "capability_gateway",
    "mode",
    "max_iterations",
    "attempt_round_limit",
    "subagent_max_concurrency",
    "tool_loading",
    "tool_output_spill",
    "turn_cost_limit_usd",
    "session_cost_limit_usd",
    "turn_token_limit",
    "turn_wall_time_limit_seconds",
    "turn_step_limit",
    "max_consecutive_format_errors",
    "step_trace",
    "edit_diagnostics",
    "edit_diagnostics_project_check",
    "shell_progress_signal",
    "symbol_map",
    "inject_budget",
    "sibling_messages",
    "stable_prefix",
    "edit_guard",
    "truncate_layer",
    "model_max_tokens",
    "model_reasoning_effort",
    "turn_limits_enabled",
    "turn_limits_autotighten",
    "allowed_commands",
    "sandbox_auto_run",
    "sandbox_auto_write",
    "same_class_exec",
    "context_prune",
    "workspace_safe_profile",
    "auto_allow",
    "permission_tier",
    "permission_tier_overrides",
    "host",
    "port",
    "web_search_provider",
    "cloud_relay_ws_url",
    "mobile_relay_ws_url",
}

# These fields change what consequential actions can run without a prompt, so the normal
# workspace override pass never applies them. `allowed_commands` is added separately only
# for a canonically trusted workspace; `auto_allow` remains user-global only.
# `permission_tier(_overrides)` 同样**只认用户档**：一个仓库里的 `.coworker/config.toml`
# 不许给自己放宽审批档位（收紧可以由既有闸门与用户自己设）。
# `tool_loading` is global-only so a repository can NEVER inject `tool_loading = "gateway"`
# to mount extra capability-discovery tools; only the legacy registry-only modes
# (`"eager"` / `"codemode"`) are explicitly accepted from workspace config in `load_config()`.
_GLOBAL_ONLY_FIELDS = {"allowed_commands", "sandbox_auto_run", "sandbox_auto_write",
                       "same_class_exec", "workspace_safe_profile",
                       "auto_allow", "permission_tier",
                       "permission_tier_overrides", "attempt_round_limit",
                       "subagent_max_concurrency", "dual_model_routing",
                       "lead_model", "worker_model", "capability_gateway",
                       "tool_loading", "fallback_model"}
_WORKSPACE_FIELDS = _FIELDS - _GLOBAL_ONLY_FIELDS


def global_config_path() -> Path:
    return state_dir() / "config.toml"


# --------------------------------------------------------------------------- #
# Writing the global config — audit fix 2026-09-19 P1-4
# --------------------------------------------------------------------------- #
#
# Until now nothing in the product could *write* the global config: `[review] enabled` (and
# `[executor]`, `[growth]`, …) could only be flipped by hand-editing `<state>/config.toml`,
# which made the review layer a switch with no handle. These helpers add a section-scoped
# writer so a CLI/endpoint can flip one table without touching the rest of the file.


def _toml_value(value: Any) -> str:
    """A TOML literal for the scalar/list values a config table carries."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


def _render_table(table: str, values: dict[str, Any]) -> str:
    lines = [f"[{table}]"]
    lines += [f"{key} = {_toml_value(value)}" for key, value in values.items()]
    return "\n".join(lines) + "\n"


def _replace_table(text: str, table: str, block: str) -> str:
    """Replace exactly one ``[table]`` block, leaving every other line untouched.

    The config file carries hand-written comments and unrelated tables; a whole-file rewrite
    would reformat them. Only the target block's lines are substituted.
    """
    lines = text.splitlines(keepends=True)
    header = f"[{table}]"
    start: Optional[int] = None
    end: Optional[int] = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if start is None:
            if stripped == header:
                start = index
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            end = index
            break
    if start is None:
        prefix = text if (not text or text.endswith("\n")) else text + "\n"
        joiner = "" if (not prefix or prefix.endswith("\n\n")) else "\n"
        return prefix + joiner + block
    end = len(lines) if end is None else end
    return "".join(lines[:start]) + block + "".join(lines[end:])


def _strip_top_level_keys(text: str, keys: set[str]) -> str:
    """Remove top-level (pre-first-table) assignments matching ``keys`` without touching tables or comments."""
    if not text or not keys:
        return text
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    in_table = False
    for line in lines:
        stripped = line.strip()
        if not in_table and stripped.startswith("["):
            in_table = True
        if not in_table and stripped and not stripped.startswith("#") and "=" in line:
            lhs = line.split("=", 1)[0].strip().strip("\"'")
            if lhs in keys:
                continue
        out.append(line)
    return "".join(out)


def update_global_table(
    table: str,
    values: dict[str, Any],
    *,
    strip_top_level_keys: Optional[set[str]] = None,
) -> dict[str, Any]:
    """Merge keys into one table of the global config; return the stored table.

    Atomic (temp file + ``os.replace``) and section-scoped: unrelated content — including
    comments and other tables — is preserved byte for byte. Keys already in the table are
    kept unless the caller passes a replacement; a value of ``None`` removes the key.
    """
    if not table or not table.replace("_", "").isalnum():
        raise ValueError(f"not a config table name: {table!r}")
    path = global_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    current = dict(_read(path).get(table) or {})
    for key, value in (values or {}).items():
        if value is None:
            current.pop(str(key), None)
        else:
            current[str(key)] = value
    if strip_top_level_keys:
        text = _strip_top_level_keys(text, set(strip_top_level_keys))
    updated = _replace_table(text, table, _render_table(table, current))
    fd, tmp_name = tempfile.mkstemp(prefix=".config-", suffix=".toml", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return dict(_read(path).get(table) or {})


def _read(path: Path) -> dict[str, Any]:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def executor_settings() -> dict[str, Any]:
    """Global-only ``[executor]`` table: the execution-backend policy
    (``backend`` / ``interactive_fallback`` / ``unattended_local`` /
    ``unattended_local_justification`` / ``image``) and the sandbox shape
    (``cpus`` / ``memory_mb`` / ``pids`` / ``disk_mb`` / ``disk_enforcement`` /
    ``network`` / ``network_allow_destinations`` / ``network_dns_resolvers`` /
    ``network_justification``).

    Unlike ``allowed_commands`` this is not a workspace-overridable grant: which
    backend a session's commands run in is a machine-level decision, so a repository
    config can never loosen it. The resource/network keys were honoured by the
    container spec from the start but had no reader until the 2026-09-19 audit fix
    (P1-5); they are validated, so a bad value fails loudly instead of being ignored.
    """
    value = _read(global_config_path()).get("executor")
    return dict(value) if isinstance(value, dict) else {}


def review_settings() -> dict[str, Any]:
    """Global-only ``[review]`` table: the independent review layer (阶段 11).

    Keys: ``enabled`` (default false), ``model`` (the independent reviewer model; empty
    means unavailable → fail closed), ``on_unavailable`` (``ask`` | ``deny``; there is no
    ``allow``), ``timeout_seconds``. Global-only for the same reason as ``[executor]``: a
    repository must never be able to switch this defence off or point it at a model.
    """
    value = _read(global_config_path()).get("review")
    return dict(value) if isinstance(value, dict) else {}


def recovery_settings() -> dict[str, Any]:
    """Global-only ``[recovery]`` table: snapshots / trash / batch-delete threshold.

    Keys: ``enabled`` (default true), ``root`` (default ``<state>/recovery``),
    ``keep_snapshot_runs`` / ``max_snapshot_bytes`` (snapshot retention),
    ``batch_delete_threshold`` (default
    :data:`coworker.recovery.DEFAULT_BATCH_DELETE_THRESHOLD`). The trash is never
    auto-pruned regardless of these values — only the explicit ``empty_trash`` action
    removes entries.
    """
    value = _read(global_config_path()).get("recovery")
    return dict(value) if isinstance(value, dict) else {}


def growth_settings() -> dict[str, Any]:
    """Global-only ``[growth]`` table: the per-turn background reflection (阶段 12).

    Keys: ``enabled`` (default **false** — a background model call the user did not ask for is
    opt-in), ``model`` (empty → the session's own model; it does not have to be a different
    model, because this is not a reviewer), ``every_n_turns`` (default 10), ``timeout_seconds``,
    ``min_turn_chars``, ``max_digest_chars``. Global-only for the same reason as ``[review]``
    and ``[executor]``: a repository must not be able to switch on background spending.
    """
    value = _read(global_config_path()).get("growth")
    return dict(value) if isinstance(value, dict) else {}


def skills_settings() -> dict[str, Any]:
    """Global-only ``[skills]`` table: skill lifecycle / curation (阶段 12).

    Keys: ``curator_enabled`` (default **true** — it only ever *moves* a folder, and the move
    is reversible), ``stale_after_days`` (30), ``archive_after_days`` (90),
    ``curate_min_interval_hours`` (24), ``auto_merge`` (default **false** — merging skills is a
    content decision, so it needs an explicit opt-in; even then only identical-content
    duplicates are merged). Global-only: a repo must not be able to arrange for files to move.
    """
    value = _read(global_config_path()).get("skills")
    return dict(value) if isinstance(value, dict) else {}


def workspace_safe_settings(global_path: Optional[Path] = None) -> dict[str, Any]:
    """Global-only ``[workspace_safe]`` table: optional sandbox autonomy profile.

    Keys: ``profile`` (``"standard"`` default | ``"workspace_safe"``).
    Global-only so a repository's ``.coworker/config.toml`` can never silently
    enable autonomous workspace writes or shell execution.
    """
    path = Path(global_path) if global_path is not None else global_config_path()
    value = _read(path).get("workspace_safe")
    return dict(value) if isinstance(value, dict) else {}


def effective_workspace_safe_profile(
    cfg: Optional[Config] = None,
    *,
    global_path: Optional[Path] = None,
) -> str:
    """Resolve the active workspace-safe profile name (``standard`` or ``workspace_safe``)."""
    from .workspace_safe import (
        PROFILE_STANDARD,
        PROFILE_WORKSPACE_SAFE,
        PROFILES,
    )

    if cfg is not None:
        raw_cfg = str(getattr(cfg, "workspace_safe_profile", "") or "").strip().lower()
        if raw_cfg == PROFILE_WORKSPACE_SAFE:
            return PROFILE_WORKSPACE_SAFE
        if (
            getattr(cfg, "sandbox_auto_run", False)
            and getattr(cfg, "sandbox_auto_write", False)
            and getattr(cfg, "context_prune", False)
        ):
            return PROFILE_WORKSPACE_SAFE
    table = workspace_safe_settings(global_path=global_path)
    raw_table = str(table.get("profile", "") or "").strip().lower()
    if raw_table in PROFILES:
        return raw_table
    return PROFILE_STANDARD


def apply_workspace_safe_profile(
    cfg: Config,
    profile: str = "workspace_safe",
) -> Config:
    """Return a copy of ``cfg`` with ``standard`` or ``workspace_safe`` preset applied."""
    from dataclasses import replace

    from .workspace_safe import get_workspace_safe_profile

    prof = get_workspace_safe_profile(profile)
    return replace(
        cfg,
        workspace_safe_profile=prof.name,
        sandbox_auto_run=prof.sandbox_auto_run,
        sandbox_auto_write=prof.sandbox_auto_write,
        context_prune=prof.context_prune,
    )


def save_workspace_safe_profile(profile: str) -> dict[str, Any]:
    """Persist the user's chosen workspace-safe profile into global ``config.toml``."""
    from .workspace_safe import normalize_profile_name

    normalized = normalize_profile_name(profile)
    return update_global_table("workspace_safe", {"profile": normalized})


def routing_settings(global_path: Optional[Path] = None) -> dict[str, Any]:
    """Global-only ``[routing]`` table: Lead/Worker dual-model routing and capability gateway.

    Keys: ``enabled`` (default false), ``lead_model`` (empty = session primary model),
    ``worker_model`` (empty = inactive), ``capability_gateway`` (default false).
    Global-only so a repository's ``.coworker/config.toml`` can never silently
    redirect model calls or enable extra discovery tools.
    """
    path = Path(global_path) if global_path is not None else global_config_path()
    raw = _read(path)
    table = raw.get("routing")
    table = dict(table) if isinstance(table, dict) else {}
    if "enabled" in table:
        enabled = bool(table.get("enabled"))
    elif "dual_model_routing" in table:
        enabled = bool(table.get("dual_model_routing"))
    else:
        enabled = bool(raw.get("dual_model_routing", False))
    lead_model = str(
        table.get("lead_model") if "lead_model" in table else raw.get("lead_model", "") or ""
    ).strip()
    worker_model = str(
        table.get("worker_model") if "worker_model" in table else raw.get("worker_model", "") or ""
    ).strip()
    if "capability_gateway" in table:
        capability_gateway = bool(table.get("capability_gateway"))
    else:
        capability_gateway = bool(raw.get("capability_gateway", False))
    return {
        "enabled": enabled,
        "dual_model_routing": enabled,
        "lead_model": lead_model,
        "worker_model": worker_model,
        "capability_gateway": capability_gateway,
    }


_LEGACY_ROUTING_TOP_LEVEL_KEYS: frozenset[str] = frozenset(
    {"dual_model_routing", "lead_model", "worker_model", "capability_gateway"}
)


def save_routing_settings(
    *,
    enabled: Optional[bool] = None,
    lead_model: Optional[str] = None,
    worker_model: Optional[str] = None,
    capability_gateway: Optional[bool] = None,
) -> dict[str, Any]:
    """Persist the user's global ``[routing]`` table into global ``config.toml``.

    Atomically migrates and removes legacy top-level routing keys so ``load_config()``
    and ``routing_settings()`` always read the same authoritative ``[routing]`` values.
    """
    raw = _read(global_config_path())
    table = raw.get("routing")
    table = dict(table) if isinstance(table, dict) else {}

    updates: dict[str, Any] = {}
    # Preserve any untouched legacy top-level routing values into `[routing]` before stripping them.
    if enabled is not None:
        updates["enabled"] = bool(enabled)
        updates["dual_model_routing"] = None
    elif (
        "enabled" not in table
        and "dual_model_routing" not in table
        and "dual_model_routing" in raw
    ):
        updates["enabled"] = bool(raw.get("dual_model_routing"))

    if lead_model is not None:
        updates["lead_model"] = str(lead_model).strip()
    elif "lead_model" not in table and "lead_model" in raw:
        updates["lead_model"] = str(raw.get("lead_model") or "").strip()

    if worker_model is not None:
        updates["worker_model"] = str(worker_model).strip()
    elif "worker_model" not in table and "worker_model" in raw:
        updates["worker_model"] = str(raw.get("worker_model") or "").strip()

    if capability_gateway is not None:
        updates["capability_gateway"] = bool(capability_gateway)
    elif "capability_gateway" not in table and "capability_gateway" in raw:
        updates["capability_gateway"] = bool(raw.get("capability_gateway"))

    has_legacy_top = any(k in raw for k in _LEGACY_ROUTING_TOP_LEVEL_KEYS)
    if updates or has_legacy_top:
        update_global_table(
            "routing",
            updates,
            strip_top_level_keys=set(_LEGACY_ROUTING_TOP_LEVEL_KEYS),
        )
    return routing_settings()


def forge_settings(global_path: Optional[Path] = None) -> ForgeConfig:
    """Global-only ``[forge]`` table: local model pin and fail-closed privacy lock."""
    path = Path(global_path) if global_path is not None else global_config_path()
    raw = _read(path)
    table = raw.get("forge")
    table = dict(table) if isinstance(table, dict) else {}
    forge_model = str(
        table.get("forge_model") if "forge_model" in table else raw.get("forge_model", "") or ""
    ).strip()
    if "forge_privacy_lock" in table:
        privacy_lock = bool(table.get("forge_privacy_lock"))
    elif "forge_privacy_lock" in raw:
        privacy_lock = bool(raw.get("forge_privacy_lock"))
    else:
        privacy_lock = True
    return ForgeConfig(forge_model=forge_model, forge_privacy_lock=privacy_lock)


def save_forge_settings(
    *,
    forge_model: Optional[str] = None,
    forge_privacy_lock: Optional[bool] = None,
) -> ForgeConfig:
    """Persist global ``[forge]`` settings into global ``config.toml``."""
    updates: dict[str, Any] = {}
    if forge_model is not None:
        updates["forge_model"] = str(forge_model).strip()
    if forge_privacy_lock is not None:
        updates["forge_privacy_lock"] = bool(forge_privacy_lock)
    if updates:
        update_global_table("forge", updates)
    return forge_settings()


def workspace_allowed_commands(workspace: str | Path) -> list[str]:
    """Command prefixes requested by repository config; advisory until workspace trust."""
    path = Path(workspace).expanduser() / ".coworker" / "config.toml"
    value = _read(path).get("allowed_commands", [])
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(v.strip() for v in value if isinstance(v, str) and v.strip()))


def load_config(
    workspace: Optional[str | Path] = None,
    *,
    global_path: Optional[Path] = None,
    workspace_trusted: bool = False,
) -> Config:
    cfg = Config()

    g = Path(global_path) if global_path is not None else global_config_path()
    global_data: dict[str, Any] = {}
    if g.is_file():
        global_data = _read(g)
        for key, value in global_data.items():
            if key in _FIELDS:
                setattr(cfg, key, value)
        # Apply global-only `[workspace_safe]` profile preset when opted in; explicit
        # top-level global booleans continue to win if hand-set by the user.
        ws_table = global_data.get("workspace_safe")
        table_profile = (
            str(ws_table.get("profile", "")).strip().lower()
            if isinstance(ws_table, dict)
            else ""
        )
        chosen = table_profile or str(cfg.workspace_safe_profile or "").strip().lower()
        if chosen == "workspace_safe":
            cfg.workspace_safe_profile = "workspace_safe"
            if "sandbox_auto_run" not in global_data:
                cfg.sandbox_auto_run = True
            if "sandbox_auto_write" not in global_data:
                cfg.sandbox_auto_write = True
            if "context_prune" not in global_data:
                cfg.context_prune = True
        elif chosen == "standard":
            cfg.workspace_safe_profile = "standard"
        # Apply global-only `[routing]` table with precedence over legacy top-level
        # routing keys, matching `routing_settings()` identically.
        routing_table = global_data.get("routing")
        if isinstance(routing_table, dict):
            if "enabled" in routing_table:
                cfg.dual_model_routing = bool(routing_table["enabled"])
            elif "dual_model_routing" in routing_table:
                cfg.dual_model_routing = bool(routing_table["dual_model_routing"])
            if "lead_model" in routing_table:
                cfg.lead_model = str(routing_table["lead_model"] or "").strip()
            if "worker_model" in routing_table:
                cfg.worker_model = str(routing_table["worker_model"] or "").strip()
            if "capability_gateway" in routing_table:
                cfg.capability_gateway = bool(routing_table["capability_gateway"])
        cfg.dual_model_routing = bool(cfg.dual_model_routing)
        cfg.lead_model = str(cfg.lead_model or "").strip()
        cfg.worker_model = str(cfg.worker_model or "").strip()
        cfg.capability_gateway = bool(cfg.capability_gateway)
        forge_table = global_data.get("forge")
        if isinstance(forge_table, dict):
            if "forge_model" in forge_table:
                cfg.forge_model = str(forge_table["forge_model"] or "").strip()
            if "forge_privacy_lock" in forge_table:
                cfg.forge_privacy_lock = bool(forge_table["forge_privacy_lock"])
        cfg.forge_model = str(cfg.forge_model or "").strip()
        cfg.forge_privacy_lock = bool(cfg.forge_privacy_lock)
        raw_fallback = str(cfg.fallback_model or "").strip() if cfg.fallback_model is not None else ""
        cfg.fallback_model = raw_fallback or None
    if workspace:
        w = Path(workspace).expanduser() / ".coworker" / "config.toml"
        if w.is_file():
            ws_data = _read(w)
            for key, value in ws_data.items():
                if key in _WORKSPACE_FIELDS:
                    setattr(cfg, key, value)
            # Legacy W40 workspace-level switching between `"eager"` and `"codemode"` only
            # (both stay strictly within the authorized registry). `"gateway"` is global-only
            # and MUST NEVER be injectable from workspace `.coworker/config.toml`.
            raw_ws_loading = ws_data.get("tool_loading")
            if isinstance(raw_ws_loading, str):
                norm_loading = raw_ws_loading.strip().lower()
                if norm_loading in ("eager", "codemode"):
                    cfg.tool_loading = norm_loading
            if workspace_trusted:
                cfg.allowed_commands = list(
                    dict.fromkeys(
                        [*cfg.allowed_commands, *workspace_allowed_commands(workspace)]
                    )
                )
    # Clamp negative / non-finite turn-limit config values to 0 (disabled) so bad
    # config.toml values can never cause 0-step false trips or NaN bypasses.
    from .turn_limits import _clamp_nonneg_float, _clamp_nonneg_int

    cfg.turn_cost_limit_usd = _clamp_nonneg_float(cfg.turn_cost_limit_usd)
    cfg.session_cost_limit_usd = _clamp_nonneg_float(cfg.session_cost_limit_usd)
    cfg.turn_token_limit = _clamp_nonneg_int(cfg.turn_token_limit)
    cfg.turn_wall_time_limit_seconds = _clamp_nonneg_float(cfg.turn_wall_time_limit_seconds)
    cfg.turn_step_limit = _clamp_nonneg_int(cfg.turn_step_limit)
    cfg.max_consecutive_format_errors = _clamp_nonneg_int(cfg.max_consecutive_format_errors)
    return cfg
