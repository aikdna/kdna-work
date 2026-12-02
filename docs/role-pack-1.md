# 岗位包（role pack）契约

> 性质：**格式契约 + 边界声明**。代码在 [`kdna-work/coworker/projects/rolepack.py`](../kdna-work/coworker/projects/rolepack.py)；
> 端到端验证在 [`e2e-workspace/verify_role_pack.py`](../e2e-workspace/verify_role_pack.py)；
> 对象模型契约见 [`contracts/project-object-model.schema.json`](../contracts/project-object-model.schema.json)。

## 1. 这一单解决什么

B5 里"岗位"只是仓内 `ROLE_LIBRARY` 的一条条目：多一个岗位 = 多改一次源码。
**岗位因此不可携带、不可分发**——而"数字员工长出来"（R22）的第一块砖，恰恰是**可复用、
可携带的岗位定义**：员工要在一个领域里持续进化，先得有说得清、装得上、验得了的岗位。

D1 把岗位升级成**一个目录 + 一份清单**的包，并且定下一条判据：

> **交付一份可安装的岗位包，装上去就能被项目按 B5 的流程取用。**

## 2. 形态

```text
field-research/                 ← 一个岗位包 = 一个目录
  role.json                     ← 一份清单（唯一必需文件；同目录其它文件随包原样走）

<state>/role-packs/             ← 本地岗位库（$COWORKER_STATE_DIR/role-packs/）
  packs/<id>/                   ← 装进来的包（原样保留，不覆盖）
  archived/<id>-<ts>/           ← 卸载 = 挪到这里（**归档不删**）
  events.jsonl                  ← 安装 / 列出 / 卸载的台账（append-only，seq 1..n）
```

## 3. 清单字段（缺一样就拒）

| 字段 | 内容 | 红线 |
|---|---|---|
| `format` | `"kdna-role-pack/1"`（**格式**标识） | 对不上就拒（形状不能猜着读） |
| `id` | 岗位 id（slug，与项目角色的 id 同一套规则） | 撞内置岗位库同名 = 拒（包不许覆盖内置岗位） |
| `identity` | 岗位名 `title` / 一句话职责 `duty` / 适用场景 `scenarios` | 缺职责或缺场景 = 拒 |
| `domain` / `kind` | 领域 / 岗位类型（`coordinator`\|`specialist`\|`reviewer`） | 缺领域 = 拒（没有领域匹配不到常驻员工） |
| `tools` | 这个岗位需要哪些工具/能力 | **必须与既有工具面同名**（现算自 B5 岗位库，见 §4）；发明新名字 = 拒 |
| `checkpoints` | 检查点：`name` + `stop` + `why` | `stop` 只能是 `human` / `review` / `criteria`（人看 / 复查 / 等判据） |
| `judgment_asset_slots` | **判断资产槽位**：`slot` + `filled`（恒空）+ `holds` | **只留槽位、不装内容**（R9）：`filled` 非空 = 拒；`holds` 必须写清"将来放什么形态的判断资产" |
| `deliverable` | 交付契约：产物种类 `kind` + `path_hint` + `contract` + **判据** `criteria` | 缺交付契约/交什么 = 拒；判据必须**能算出 pass/fail**（与 B5 判据库同一口径）|
| `version` | 这个包自己的语义版本（`1.0.0`） | 缺版本或不是自然语义版本 = 拒 |
| `source` | 来源：`kind` + `ref`（+ `note`） | 缺来源 = 拒（来路不明的包不许装） |
| `templates`（可选） | 包自带的模板（B5 模板形状），说明"这个岗位在哪种活里被取用" | 阶段只能引用本包岗位或内置岗位；判据同上 |

`criteria` 有两种写法：**判据库 id**（`"c-no-placeholder"`，推荐——库里改一次所有包跟着改）
或**一条完整判据对象**（`{"id","title","form","params"}`，给还没进库的新判据留的路）。
两种都过同一个 `validate_criterion`：**只有自然语言的"判据"进不来**。

## 4. 工具面为什么不另抄一份

`tool_surface()` **现算**自 B5 的 `ROLE_LIBRARY`（`coworker.projects.rolepack.tool_surface`），
不维护第二份名单——两份名单就是两份真相：抄一份，装包时认的是抄的那份，而项目里跑的是岗位库那份。
改工具面的唯一入口仍然是 B5 岗位库。

## 5. 三个动作

| 动作 | 做了什么 | 留痕 |
|---|---|---|
| **安装** `install(path)` | 先校验（红线在**装的时候**就把住），再原样放进 `packs/<id>/` | 台账一行：`action=install` + 包 id + 版本 + **清单 sha256** + 装到哪 + 谁 + 为什么 |
| **列出** `list(include_archived=)` | **纯读**本地库（坏包与已归档的也列出来，不藏事），另记一行 | 台账一行：`action=listed` + 列出几条（装着的 / 归档的） |
| **卸载** `archive(id)` | 挪进 `archived/<id>-<ts>/`——**归档而不是抹掉**（与项目/员工的"归档不删"同一条规矩） | 台账一行：`action=uninstall` + **撤销人** + 原因 + 留下的文件清单 |

台账用的是**仓里既有的那一种形态**（`state_owner.py` 的 `owner_lifecycle.jsonl`、
`skills/ledger.py` 的 `skills-ledger.jsonl`）：append-only 的 JSONL，一行一个事件，
`seq` 从 1 连续递增（`events_intact()` 能核）。**没有第二套总线、没有数据库。**

安装**不覆盖**已装的包：换版本先卸载（归档）再装——包不许互相覆盖，历史必须留得住。

## 6. 装上去怎么被项目取用（与 B5 的关系）

`RolePackCatalog` 是唯一的新接口：**内置岗位库 ∪ 已装岗位包**（含包带的模板），并且
每个岗位带一份 `origin`（`builtin` 还是 `pack`，包里还有 id / 版本 / 清单摘要 / 来源）。

B5 的两条老路照旧，只是多了一层目录：

1. `draft_plan(requirement, …, catalog=…)`：一句需求 → 匹配模板（内置 ∪ 包）→ 解析模板（岗位在目录里、
   判据在判据库里）→ 计划的"编制"里每个岗位都带 `origin`；
2. `PlaybookService.apply`：按计划的编制加人（`add_member`）→ 派活（`dispatch`）。
   岗位来自包的，**来路落在两处**：`role-pack-origins` 检查点（人可读）+ 派单事件的 `refs.role_origin`
   （进项目事件流，可回放）。

`PlaybookService.role_provenance(project_id, role_id)` 把这件事读成一条**可引用的读数**：
`in_builtin_library`（这个 id 在不在内置库）+ `origin`（来路）+ `tasks` + `dispatch_events`。

**坏包等于不在**：清单被改坏（例如有人往判断资产槽位里塞了内容）的包不会进目录，
`role()` 返回 `None`、它带的模板也从模板库里消失——**不带病上阵**，也不静默降级到内置岗位。

## 7. 与 D2 / D3 的接口（这一单**不做**什么）

**D1 只做"岗位可携带"，不做"员工转正"。** 包里描述的是**岗位**（R21：槽是槽、人是人），
清单里**没有任何字段**能表达"某个员工"——没有名字、没有头像、没有记忆。已经写死的接续：

| 后续 | 怎么接上 |
|---|---|
| **D2 首个岗位跑通**（派单→执行→交付→人验收） | 岗位从哪来已经**可读**（`role_provenance`）：D2 的执行链只要按 `role_id` 取岗位，来源信息已经随计划与事件流在；包带的**模板**给出"至少一件活"的默认形状 |
| **D3 协作面**（互委 / 交接） | 互委要回答"谁有资格接这件活"——岗位 id + `deliverable` + `checkpoints` 是**可携带的资格声明**；两个项目用同一个包 = 同一份岗位定义，交接不必重新解释口径 |
| **员工（常驻 / 项目员工）** | 员工的**岗位说明书**（`Charter`）应当由**包 + 项目经验**长出：本单只提供"包"这一半，且**不写员工记录、不改名册**（`RolePackStore` 与 `coworker.employees` 无耦合）|
| **判断资产** | 槽位是**空的**，且被机检盯着（§3 + 负向对照③）。往里装内容是 R9 之后的事，本单只留位置与形状 |

## 8. 未验范围（本单）

1. **没有 GUI**：装/列/卸只有 CLI（`role-pack-install` / `role-packs` / `role-pack-uninstall`）与服务层接口，
   界面入口与权限点未做。
2. **没有跨机器分发**：包目前是本地目录；签名、来源校验、注册中心、版本升级策略都没做
   （`source` 只是**声明**，不是被验证过的来源）。
3. **包与常驻员工名册没有接线**：包里没有员工字段，`coworker.employees` 也不知道岗位包的存在。
4. **打包/发行未验**：`role-packs/` 目录要不要进 wheel（`pyproject` 的 `package-data`）没有验证，
   目前与既有的 `data/packs` 一样只保证在源码树里可用。
5. **模板匹配仍是确定性关键词打分**：包的模板与前缀相同的需求之间，靠关键词命中数（含同分按 id 排序）；
   真实分发场景下的匹配质量**未量**。
6. **`listed` 也记一行**：把"读"也写进台账是一个取舍（可审计 vs 台账更长），真实使用频率下的噪音**未量**。
7. 只有 macOS + `.venv` python 上跑过（与仓里其它 e2e 相同）。
