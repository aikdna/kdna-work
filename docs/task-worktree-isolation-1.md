# 任务级 worktree 隔离 —— 与"事后快照"的边界

> 阶段 **17p / 施工单 B8-B**。契约坐标：`coworker.projects.worktree`（代码）·
> `e2e-workspace/verify_task_worktree_isolation.py`（证据）·
> `contracts/project-object-model.schema.json`（`tasks[].isolation`）。

## 一、两个机制，各管一件事（**不许混成一个**）

这两件事以前只有一件（事后快照），现在多了一件（任务级隔离）。它们**不叠加成一条链**：
快照管"这一份字节改坏了"，worktree 管"这整个任务跑偏了"。

| | **事后快照**（既有：`coworker.recovery`） | **任务级 worktree**（本单：`projects.worktree`） |
|---|---|---|
| **管什么** | 一个文件在**改动之前**的那份字节 | 一个任务执行期间**所有的**写动作落在哪里 |
| **单位** | **文件**（一个 path 一份快照） | **任务**（一个任务一棵工作树 + 一条分支） |
| **什么时候起效** | 改**之前**（`snapshot_many` → 再改） | **任务开始之前**（先建隔离区，再干活） |
| **落在哪** | `<state-dir>/recovery/ns/<run>/`（状态目录里） | 主工作树**之外**的 git 工作树（默认兄弟目录 `.<name>-worktrees/<task_id>`） |
| **对主分支的影响** | 无（它只拷文件；改还是改在原处） | **零**：任务在它自己的分支上干活，主分支工作树不被写 |
| **谁能回退** | `RecoveryStore.restore_snapshot(id)`（**一份**文件的后退） | `WorktreeManager.rollback(task_id)`（整件任务回到分叉点） |
| **谁负责合回** | 不适用——它本来就在原处 | **人/负责人显式动作**：`fork_task_worktree()` 把成果提交成隔离区分支上的一个提交并给 `diff --stat` + 逐文件 sha256；**并进主分支是另一个决定**，不在这个函数里 |
| **失败时谁回收** | `RecoveryStore._prune()`：按 `keep_n_runs` / `max_n_bytes` 自动裁（保留策略写在类里） | `WorktreeManager.remove(task_id)`：**脏工作树拒删**（回收是数据决定，不是顺手清理）；分支默认保留（`keep_branch=True`） |
| **什么时候它帮不上忙** | 任务整体跑偏、改了一堆文件、还提交了——快照一份份铺回去会得到自相矛盾的状态 | 只想拿回某一个文件在某一轮之前的那几行字节——工作树回退是整件任务的事，粗得多 |

**两条路都保留，各修各的。** 隔离区**不**替代快照：回退到分叉点用的是 git
（`reset --hard`），**不是**把快照一份份铺回来——混起来就会出现"回退了但字节没回退"。

## 二、不污染主分支：可证的读数

施工单要的是一条**前后对照**的读数（`git status` / 分支 / `git worktree list` / `HEAD`）：

| 读数 | 基线（任务开工前） | 隔离区里写了文件之后 | 结论 |
|---|---|---|---|
| `git -C <主工作树> rev-parse --abbrev-ref HEAD` | `main` | `main` | 没换分支 |
| `git -C <主工作树> rev-parse HEAD` | `<base>` | `<base>` | 没提交 |
| `git -C <主工作树> status --porcelain` | `""` | `""` | **没被动过** |
| `git -C <主工作树> worktree list` 的**主工作树那一条** | `<path> <base> [main]` | `<path> <base> [main]` | 那一条没变（多出来的是隔离区自己那一行） |
| `git -C <隔离区> status --porcelain` | `""` | `?? deck/lesson-01.md` … | 改动**确实发生在隔离区** |

> 注：`git worktree list` 的输出按最长路径对齐，所以比的是**主工作树那一条记录**（路径 +
> 提交 + 分支），不是整行文本——比对齐不是判据。

## 三、分叉回退：可证的读数

跑偏的形状：在隔离区里删掉一页、加一个错页、提交。然后回退：

| 读数 | 回退前 | 回退后 |
|---|---|---|
| 隔离区 `HEAD` | 跑偏提交 `<drift>` | `<base>`（= 分叉点） |
| 隔离区 `status` | 干净 | 干净，且**只剩分叉点那份字节**（分叉/跑偏带进来的都不在） |
| 主工作树 `HEAD` | `<base>` | `<base>` |
| 主工作树 `status` | `""` | `""` |

即：**回退只发生在隔离区里，主分支无损**。注意语义是"回到**分叉点**"，不是"回到我上一个
满意的提交"——分叉提交带进来的东西也会一起没了，这正是这个机制该有的粗粒度。

## 四、与 B1 对象模型对齐（不另造任务概念）

| 对象模型里的东西 | 隔离在这里怎么落 |
|---|---|
| **任务**（`TaskRecord`） | 隔离区是任务的**属性**：`isolation = {task_id, main_workspace, path, branch, base_commit, state, …}`。**没有**第二个"任务"概念 |
| **产物**（`Artifact`） | 分叉出来的每个文件进 `project.artifacts`，带 `sha256` 与 `task_id`（指向同一件任务） |
| **复查/派单/汇报**（B4 的五类一等事件） | 建隔离区 → `dispatch`；分叉 → `report`；回退/回收 → `review`。都带 `refs.task_id`。**不新增事件类型** |
| **状态** | `isolation.state` ∈ `{ready, rolled_back, removed, failed}`（`worktree.WORKTREE_STATES`，契约门按这份清单核） |

## 五、失败的口径：具名拒绝，**绝不悄悄退回共享工作树**

与 `subagents.runner._resolve_workspace` 的 fail-closed 同一条纪律：

| 情形 | 结果 |
|---|---|
| 主工作树不是 git 仓 | `{"ok": false, "error": "工作树: 主工作树不是 git 仓——…（fail-closed）"}` |
| 工作树建不出来（分支名冲突等） | `{"ok": false, "error": "工作树: 建不出隔离区（fail-closed）：…"}` |
| 同一个 `task_id` 第二次注册 | `{"ok": false, "error": "…已经有隔离区了…一个任务一个隔离区"}` |
| 脏工作树要回收 | `{"ok": false, "error": "…还有未提交的改动，拒删…"}` |

## 六、未验范围

- 真 GUI 里的隔离区视图（本单只做能力面与读数）；
- 多个任务**同时**在各自隔离区里跑（注册表按任务 id，但并发调度不在本单）；
- 隔离区分支**并回主分支**的那一步（本单只做到"分叉出一份可带走的提交 + 逐文件 sha256"；
  合并策略是有意的另一个决定）；
- 非 git 工作树的替代隔离形态（目录级 `dir` 隔离是 `subagents` 那条路的既有能力，
  本单没把它接到任务上）；
- 隔离区跨机器/跨用户共享（不在本单）。
