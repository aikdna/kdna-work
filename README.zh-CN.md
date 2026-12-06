<div align="center">
  <img src="brand/svg-sources/kdnawork-logo-full.svg" width="84" height="84" alt="KDNA Work" />
  <h1>KDNA Work</h1>
  <p><strong>本地优先的 AI 桌面工作台，用于处理文件和推进项目。</strong></p>
  <p><strong><a href="https://github.com/aikdna/kdna-work/releases/latest">下载 KDNA Work 预览版（Mac）</a></strong><br />Apple Silicon · macOS 13.5 或更新版本</p>
  <p>接入自己的模型，打开本地文件夹即可开始任务。需要沿用作者的标准时，授权挂入可携带的 <code>.kdna</code>。Work 会带入相关判断、适用条件和边界，并保留回看原文的入口。</p>
  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="License: Apache-2.0" /></a>
    <a href="https://github.com/aikdna/kdna"><img src="https://img.shields.io/badge/.kdna%20Container-0.6.0-1f6feb.svg" alt=".kdna Container 0.6.0" /></a>
    <a href="#在-macos-上安装"><img src="https://img.shields.io/badge/macOS-Apple%20Silicon-black.svg" alt="macOS Apple Silicon 安装包" /></a>
    <a href="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml"><img src="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml/badge.svg?branch=main" alt="main 分支 CI" /></a>
  </p>
  <p>
    <a href="#从源码运行">从源码运行</a> · <a href="README.md">English</a> · <a href="https://aikdna.cn">中文官网</a> · <a href="ARCHITECTURE.md">系统架构</a> · <a href="CONTRIBUTING.md">贡献指南</a>
  </p>
</div>

KDNA Work 源于吴恩达（Andrew Ng）团队以 MIT 开源的 OpenWorker `0.1.7`。独立分叉后的 120 天里，私有开发主线累计纳入 2,153 次提交。以 2026 年 12 月 2 日公开的源码为准，忽略空白变化后，核心源码中 **82.1%** 的行相对冻结上游为新增或改写，**17.9%** 保留了上游文本。这段开发把 `.kdna` 判断文件的精确选读与溯源、项目协作和成果回溯带进桌面工作流程。感谢 OpenWorker 和 aisuite 的贡献。 [分叉沿革与复算规则](docs/source-history.md) · [上游出处](UPSTREAM.md) · [第三方声明](NOTICE)

## 在 macOS 上安装

KDNA Work 在 1.0 之前发布的版本均为公开预览版。DMG 已通过 Apple 公证。应用使用 Apple 向 **Gaoqing Shang Goutong (Shenzhen) Technology Co., Ltd.** 签发的 Developer ID Application 证书签名。

把 Apple 芯片版 DMG 和对应的 `.dmg.sha256` 校验文件保存到同一个空文件夹。在该文件夹打开终端并运行以下命令。 [最新预览版](https://github.com/aikdna/kdna-work/releases/latest)

```sh
shasum -a 256 -c ./*.dmg.sha256
```

校验通过后，打开 DMG，把 KDNA Work 拖入「应用程序」。从 0.1.2 升级时，请先退出 KDNA Work，在访达提示时选择「替换」，再从「应用程序」重新打开。升级会保留工作区、模型设置和已安装的判断资产。

从 0.1.3 开始，可以在「设置 → 外观 → 检查更新」查看后续版本。检查更新无需登录。

在访达中右键点击已安装的应用并选择「显示包内容」，即可在 `Contents/Resources` 查看许可和署名。

## 从源码运行

以下命令适用于 macOS 或 Linux 的终端。安装 Git、Make、Python 3.12 和包含 npm 的 Node.js 22。配置脚本也支持 Python 3.11 和 3.13。构建原生桌面版还需要 Rust 稳定版和相应平台的 Tauri 依赖。 [各平台依赖](CONTRIBUTING.md#prerequisites)

```bash
git clone https://github.com/aikdna/kdna-work.git
cd kdna-work
make setup

mkdir -p .build/workspace
export COWORKER_STATE_DIR="$PWD/.build/local-state"
export COWORKER_LIBRARY_DIR="$PWD/.build/library"
export COWORKER_KDNA_CLI_JS="$PWD/kdna-work/packaging/native-runtime/node_modules/@aikdna/kdna-cli/src/cli.js"
.venv/bin/kdna-work-server --host 127.0.0.1 --port 8765 --cwd "$PWD/.build/workspace"
```

在仓库目录另开终端，启动浏览器界面。

```bash
COWORKER_STATE_DIR="$PWD/.build/local-state" npm --prefix kdna-work/surfaces/gui run dev
```

打开 Vite 提示的本地地址，完成首次设置后连接本机 Ollama 或自带的模型服务。 [模型配置](docs/CONFIGURATION.md)

### 跑一个代码审查示例

从公开《代码审查》判断系统选读两条判断，回看出处。同一个修复，在测试证据齐备或缺失时会得到怎样的结论？示例附带免 API Key 的本地复现。 [查看复现步骤](docs/examples/code-review/README.md#简体中文)

[![在 KDNA Work 里复开 Markdown 审查记录，会话中保留本轮判断出处](docs/examples/code-review/reopened-work-file.png)](docs/examples/code-review/README.md#简体中文)

## 为什么做 KDNA Work

KDNA Work 把 AI 执行、本地文件和项目沟通放在同一个工作区。

1. **可溯源的判断驱动执行**：挂载开放便携的 [`.kdna`](https://github.com/aikdna/kdna) 判断文件来约束交付标准，并让你清楚看见**哪一条专业取舍具体改变了哪句话、哪项建议或哪个数值**。初次使用也无需先有 `.kdna`——从一句要求和一个本地文件夹即可直接开工。
2. **本地优先，免账号，自带模型**。会话、设置和工作文件保存在本机。可以接入自带的模型服务，或使用本机 **Ollama**。调用已连接的在线服务时会使用网络。
3. **交付可改可复开的成品**。直接读写 **Word（`.docx`）**、**Excel（`.xlsx`，保留原公式与版式）**、PowerPoint（`.pptx`）、代码与项目目录，并使用逐轮检查点、分级审批、命令限制、可选容器和 Git worktree 隔离。

---

## 核心能力一览

- **判断库和创作工坊**。打开、创作、核对和修订容器格式为 `0.6.0` 的 `.kdna` 文件，选读具体判断、适用条件和出处，也可从判断库进入可选探索与本地预览。在「判断洞察」确认候选个人判断。
- **项目协作**。超级助手与项目负责人启动项目，由负责人向专员和复核成员派单。成员会话显示收发消息和可展开的执行过程。项目面板汇集团队分工、进展和成果。
- **本地工具和检查点**。处理文件、运行获准的命令并安排定时任务，通过逐轮检查点回看或撤销工作区变更。 [操作风险规则](kdna-work/coworker/risk.py) · [任务工作树隔离](docs/task-worktree-isolation-1.md)
- **桌面运行时和 MCP**。桌面版随附基于 Node.js 22 LTS 的 KDNA Core `0.37.15`、Read `0.13.9` 和 CLI `0.47.5`。可选的 KDNA MCP `0.8.9` 独立安装，由操作者指定允许读取的资产。 [MCP 配置](docs/CONFIGURATION.md#4-mcp-servers-mcpjson)
- **开源发行版**。随附的 `product.json` 禁用云账号。可选的产品配置和开放的 Companion Edge 协议支持独立部署。 [Companion Edge 协议](docs/protocols/companion-edge.md)

---

## AIKDNA 生态全景

| 产品 | 仓库 / 获取渠道 | 许可 | 账号与模型边界 | 适用场景 |
| :--- | :--- | :--- | :--- | :--- |
| **协议、CLI、Skills 与 MCP** | [`aikdna/kdna`](https://github.com/aikdna/kdna) · [`kdna-cli`](https://github.com/aikdna/kdna-cli) · [`kdna-skills`](https://github.com/aikdna/kdna-skills) · [`kdna-assets`](https://github.com/aikdna/kdna-assets) | Apache-2.0 | 永久免账号（100% 本地） | 开发者、CI 流水线及 Claude Code / Cursor / Codex 等 Agent 创作与加载 `.kdna` |
| **KDNA Reader** | [`aikdna/kdna-reader-releases`](https://github.com/aikdna/kdna-reader-releases) | 免费 macOS 二进制 | 本地阅读零登录 | 原生 `.kdna` 阅读与 3D 双螺旋检视 |
| **KDNA Work** *（本仓）* | [`aikdna/kdna-work`](https://github.com/aikdna/kdna-work) | **Apache-2.0** | **自带模型** · 单机可跳过登录；跨设备与权限能力使用 `AIKDNA ID` | 全开源本地桌面 AI 工作站：真实文件交付、`.kdna` 创作与内嵌阅读 |
| **Companion Edge (`sealed/1`)** | [`docs/protocols/companion-edge.md`](docs/protocols/companion-edge.md) | **Apache-2.0**（协议与桌面端） | 自托管局域网/中继或可选发行配置 | 面向外部伴侣客户端与移动端的端到端加密（RFC 9180 HPKE）协议 |

---

## 开源边界与可持续性

- **本地开源内核永不锁定（`Apache-2.0`）**：`.kdna` 开放格式与 KDNA Work 本地桌面端持续以 `Apache-2.0` 开源、零供应商锁定；单机使用无需注册账号，且零后台云端心跳。
- **自带模型**：当前版本不附带免费 LLM 额度，也不售卖 token——直接接入你自己的模型 API Key 或本机 Ollama。
- **可选 `AIKDNA ID` 与生态服务**：单机工作无需账号；**`AIKDNA ID`** 作为**权限控制与跨设备信息共享基础设施**，用于手机端 `aikdna` 配对、跨设备远程派活及后续跨设备共享能力。商业手机端与可选生态服务独立演进，绝不封闭本地开源使用。

完整说明请参阅 [`OPEN_CORE.md`](OPEN_CORE.md)。

---

## 文档导航

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Tauri + Python 侧车架构、本地存储布局与本地/云端边界
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) — `config.toml`、自带模型 / Ollama 与环境变量权威指南
- [`docs/local-model-configuration.md`](docs/local-model-configuration.md) — 本地 Ollama 与自定义 OpenAI 兼容模型快速配置
- [`OPEN_CORE.md`](OPEN_CORE.md) — 透明的开闭源边界与商业可持续说明
- [`SUPPORT.md`](SUPPORT.md) — 平台支持层级（Tier 1：macOS Apple Silicon；Tier 2：社区源码构建）与边界声明
- [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) · [`TRADEMARK.md`](TRADEMARK.md) · [`UPSTREAM.md`](UPSTREAM.md) · [`LICENSE`](LICENSE) · [`NOTICE`](NOTICE)

---

## 许可与致谢

本项目采用 **[Apache License 2.0](LICENSE)** 许可协议（上游 MIT OpenWorker / `aisuite` 及第三方许可声明见 [`NOTICE`](NOTICE) 与 [`UPSTREAM.md`](UPSTREAM.md)）。商标与品牌标识使用规则见 [`TRADEMARK.md`](TRADEMARK.md)。
