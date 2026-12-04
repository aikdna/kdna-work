# KDNA Work source history and comparison

KDNA Work began as an independent fork of Andrew Ng’s MIT-licensed OpenWorker 0.1.7. Over the 120 days after the fork, 2,153 commits reached the private development mainline. That history includes code, tests, documentation, and other engineering work. The repository published on December 2, 2026 preserves the OpenWorker MIT license and credits OpenWorker and aisuite. [Upstream provenance](../UPSTREAM.md) · [Third-party notices](../NOTICE)

KDNA Work 源于吴恩达团队以 MIT 开源的 OpenWorker 0.1.7。独立分叉后的 120 天里，私有开发主线累计纳入 2,153 次提交，涵盖代码、测试、文档与工程工作。2026 年 12 月 2 日公开桌面源码，保留 OpenWorker 的 MIT 许可及 OpenWorker、aisuite 的署名。 [上游出处](../UPSTREAM.md) · [第三方声明](../NOTICE)

## Public source snapshots · 公开快照

| Snapshot | Source coordinate |
| --- | --- |
| Frozen OpenWorker baseline | [`01b6f83b3927e02912dda84bb392942c13ca70d1`](https://github.com/andrewyng/openworker/tree/01b6f83b3927e02912dda84bb392942c13ca70d1) |
| KDNA Work public snapshot, December 2, 2026 | [`998aaa0caefe23a73516eacfb46de84f5e18fd1f`](https://github.com/aikdna/kdna-work/tree/998aaa0caefe23a73516eacfb46de84f5e18fd1f) |

| Measure | Result |
| --- | ---: |
| KDNA Work core source files · 核心源码文件 | 656 |
| KDNA Work physical source lines · 物理行 | 294,609 |
| Added or reworked · 新增或改写 | 241,945 (**82.1%**) |
| Retained upstream text · 保留上游文本 | 52,664 (**17.9%**) |
| Upstream lines removed · 删除的上游行 | 8,303 |
| Net added lines · 净增行 | 233,642 |

## Reproduce · 复算

Run this from the repository root with Python 3.11 or later and Git. The script fetches the two public snapshots into a temporary bare repository.

在仓库根目录使用 Python 3.11 或更新版本和 Git 运行以下命令。脚本从公开仓将两个快照取入临时裸仓。

```sh
python3 scripts/measure_fork_source.py
```

The script aligns the Work snapshot’s `kdna-work/` subtree with the OpenWorker root. It counts Python in `coworker/` and TypeScript, JavaScript, and styles in `surfaces/gui/src/`. The Rust paths are `surfaces/gui/src-tauri/src/` and `stt/src/`. The rules exclude tests, mocks, fixtures, declarations, generated and vendored source, and the shared `kdna-reader-core` directory. Physical lines include comments and blank lines. Git compares the trees with `--ignore-all-space --find-renames=50% --numstat`. The proportions use the Work snapshot’s counted physical lines as the denominator. A replacement contributes an addition and a removal. [Exact path rules and calculation](../scripts/measure_fork_source.py)

脚本将 Work 快照的 `kdna-work/` 子树与 OpenWorker 根目录对齐。统计 `coworker/` 下的 Python，`surfaces/gui/src/` 下的 TypeScript、JavaScript 和样式，以及桌面壳和语音的 Rust 源码。排除测试、模拟代码、夹具、声明、生成代码、第三方代码和共享的 `kdna-reader-core`。物理行含注释与空行。Git 以 `--ignore-all-space --find-renames=50% --numstat` 比较，替换计一次增行和一次删行。比例以 Work 快照统计到的物理行数为分母。 [精确匹配规则和计算](../scripts/measure_fork_source.py)
