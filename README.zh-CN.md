<div align="center">
  <img src="brand/svg-sources/kdnawork-logo-full.svg" width="64" height="64" alt="KDNA Work" />
  <h1>KDNA Work</h1>
  <p><strong>开源（Apache-2.0）、本地优先的桌面 AI Agent 工作台：直接面向本机文件夹、Office 文档、代码与 Git 仓库开展工作，并原生支持跨模型复用的 <a href="https://github.com/aikdna/kdna"><code>.kdna</code></a> 判断文件，兼容主流模型服务与本机 Ollama。</strong></p>
  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="License: Apache-2.0" /></a>
    <a href="https://github.com/aikdna/kdna"><img src="https://img.shields.io/badge/Protocol-aikdna%2Fkdna%20(0.6.0)-1f6feb.svg" alt="Protocol: aikdna/kdna (Container 0.6.0)" /></a>
    <a href="https://github.com/aikdna/kdna-work/releases/tag/v0.3.1"><img src="https://img.shields.io/badge/macOS%20Apple%20Silicon-v0.3.1%20公开预览版-black.svg" alt="v0.3.1 公开预览版" /></a>
    <a href="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml"><img src="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml/badge.svg?branch=main" alt="main 分支 CI" /></a>
  </p>
  <p>
    <a href="https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg"><strong>DMG 直链（v0.3.1）</strong></a> · <a href="https://github.com/aikdna/kdna-work/releases/tag/v0.3.1">GitHub Releases</a> · <a href="examples/README.md"><strong>可复跑示例</strong></a> · <a href="https://kdnahub.com/zh/"><strong>KDNA Hub（开放判断资产库）</strong></a> · <a href="https://github.com/aikdna/kdna"><strong>主协议仓（<code>aikdna/kdna</code>）</strong></a> · <a href="https://kdnawork.com">kdnawork.com</a> · <a href="README.md">English</a>
  </p>
</div>

```bash
brew tap aikdna/tap && brew install --cask kdna-work
```

> **macOS Apple Silicon（`v0.3.1` 公开预览版，已通过 Apple 公证）：** 通过上方 Homebrew 一行安装，或直接下载 [DMG 安装包](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg)（[SHA-256](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg.sha256)），体验 [2 个可复跑多步示例](examples/README.md)，前往 [KDNA Hub](https://kdnahub.com/zh/) 浏览公开 `.kdna` 判断资产，或在主协议仓 [`aikdna/kdna`](https://github.com/aikdna/kdna) 查阅 Container `0.6.0` 开放规范。Linux / 源码启动见[从源码运行](#从源码运行)。

<p align="center">
  <img src="docs/assets/kdnawork-workbench-preview.png" width="960" alt="KDNA Work 桌面工作台界面示意：三栏本地工作区协同审阅项目文件、挂载 .kdna 判断文件并产出可溯源交付物" />
  <br />
  <sub>界面示意：KDNA Work 三栏桌面工作台，在同一界面内审阅本机项目文件、挂载 <code>.kdna</code> 判断文件并保留出处回溯。</sub>
</p>

打开一个本地文件夹，连上你偏好的模型服务或本机 **Ollama**，即可围绕真实文件、表格、演示稿与代码推进多步工作。当一项任务需要遵循团队规范，或沉淀你自己的**选择、品味与判断**时，可以从本机或 [KDNA Hub](https://kdnahub.com/zh/) 挂入便携的 [`.kdna`](https://github.com/aikdna/kdna) 判断文件。KDNA Work 会按需带入相关原则、适用条件与停手边界，并保留每一处决策的出处回溯。

---

KDNA Work 源于吴恩达（Andrew Ng）团队以 MIT 开源的 OpenWorker `0.1.7`。独立分叉后的 120 天里，私有开发主线累计纳入 2,153 次提交。以 2026 年 12 月 2 日公开的源码为准，忽略空白变化后，核心源码中 **82.1%** 的行相对冻结上游为新增或改写，**17.9%** 保留了上游文本。这段开发把 `.kdna` 判断文件的精确选读与溯源、项目协作和成果回溯带进桌面工作流程。感谢 OpenWorker 和 aisuite 的贡献。 [分叉沿革与复算规则](docs/source-history.md) · [上游出处](UPSTREAM.md) · [第三方声明](NOTICE)

## 在 macOS 上安装

KDNA Work `0.3.1`（以及 `1.0` 之前发布的版本）均为**公开预览版**。DMG 已通过 Apple 公证，使用 Apple 向 **Gaoqing Shang Goutong (Shenzhen) Technology Co., Ltd.** 签发的 Developer ID Application 证书签名。

**方式一：Homebrew Cask 一行安装（推荐）**

```bash
brew tap aikdna/tap && brew install --cask kdna-work
```

**方式二：DMG 直链 + SHA-256 校验安装**

把 Apple 芯片版 DMG（[高速直链](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg) · [GitHub Releases](https://github.com/aikdna/kdna-work/releases/tag/v0.3.1)）和对应的 [`.dmg.sha256`](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg.sha256) 校验文件保存到同一个空文件夹，在该文件夹打开终端运行以下命令：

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

打开 Vite 提示的本地地址，完成首次设置后连接本机 Ollama 或你配置的模型服务。 [模型配置](docs/CONFIGURATION.md)

### 可直接复跑的多步示例

仓库提供两个开箱可跑的本地多步 Agent 工作示例（默认本地确定性复跑，也支持 `--mode live` 连接你配置的模型服务或本机 Ollama）：

1. **[示例 1 — 本地工作区多步巡检与修订](examples/01-general-agent-workspace-audit/README.md)**：打开本机项目目录，连续审阅代码与文档、产出结构化审查清单并应用最小修复补丁，每次写盘经由审批阶梯确认并留存可回滚的轮次检查点。
2. **[示例 2 — 挂载 `.kdna` 引导代码审查与安全刹车](examples/02-kdna-guided-review-and-brakes/README.md)**：以只读方式挂载仓库自带的公开《代码审查》判断系统（`1.0.2`），经由 `@aikdna/kdna-cli@0.49.2` 展示元信息轻量响应、域外零透传、安全边界自动触发，以及带 `read_trace` 引用校验的多步 PR 审查。

全部命令与说明见 [`examples/README.md`](examples/README.md)，也可以按桌面浏览器走查体验：[复开一份带判断出处的审查记录](docs/examples/code-review/README.md#简体中文)。

## 为什么做 KDNA Work

KDNA Work 把 AI 执行、本地文件与可溯源的人类判断放在同一个桌面工作区里。

1. **沉淀你的选择、品味与判断，并全程可溯源**：把真实工作里长出来的取舍偏好、审美分寸与停手边界，整理为开放便携的 [`.kdna`](https://github.com/aikdna/kdna) 判断文件（Container `0.6.0`），也可随时挂入 [KDNA Hub](https://kdnahub.com/zh/) 上的公开标准。每次产出都能回看具体是哪条原则、适用条件或边界影响了最终建议。
2. **本地优先，不绑定单一模型**：会话记录、笔记、记忆与工作文件都留在你的本机。你可以连接主流在线模型，也可以使用本机 **Ollama**（当前开源预览版不附带免费模型额度；仅在调用在线模型或已连接服务时使用网络）。
3. **交付可改可复开的成品与纵深安全**：直接读写 **Word（`.docx`）**、**Excel（`.xlsx`，保留原公式与版式）**、PowerPoint（`.pptx`）、代码与项目目录，并配备逐轮检查点与撤销、分级审批、硬底线命令保护、可选容器执行和 Git worktree 任务隔离。

---

## 核心能力一览

- **判断库与创作工坊**。打开、创作、核对和修订容器格式为 `0.6.0` 的 `.kdna` 判断文件——支持从本机离线 Whisper 语音访谈、本地文件夹/文档/Git 记录、历史任务会话或既有 `.kdna` 文件出发。发布前支持字段级 `kdna diff` 对比、内嵌 3D 阅读器实时预览，以及裸模型与挂入 `.kdna` 的并排试跑。
- **只读挂载本地 `.kdna` 与人工审阅修订提案**。导入并只读挂载本机 `.kdna` 文件——无论是 KDNA Hub 公开标准、本机创作工坊产物，还是从 AIKDNA 导出的个人 `.kdna` 文件（统一容量上限：客户端单文件 `16 MiB`、加密包体 `24 MiB`、内部解码安全上限 `64 MiB`）。按需加载支持轻量元信息回应、域外零透传、安全边界自动触发与 `read_trace` 引用校验；原文件在磁盘上始终只读，任何修订提案都需经人工审阅 `kdna diff` 后方可执行。
- **项目协作**。超级助手与项目负责人启动项目，由负责人向专员和复核成员派单。成员会话展示收发消息与可展开的执行过程，项目面板汇总分工、进展和交付物。
- **本地工具、聊天频道与检查点**。处理文件、运行获准的命令、安排定时任务、接入免公网 IP 的双向聊天频道（飞书/Lark、Telegram、Slack、邮件），并通过逐轮检查点回看或撤销工作区改动。 [操作风险规则](kdna-work/coworker/risk.py) · [任务工作树隔离](docs/task-worktree-isolation-1.md)
- **桌面运行时和 MCP**。内置基于 Node.js 22 LTS 的 `@aikdna/kdna-core@0.39.2`、`@aikdna/kdna-read@0.15.2` 与 `@aikdna/kdna-cli@0.49.2`（Container `0.6.0`）。可选的文件绑定 KDNA MCP 服务（`@aikdna/kdna-mcp-server@0.11.0`，精简 4 工具面：`kdna.catalog`、`kdna.read`、`kdna.diff`、`kdna.propose`）独立安装，只读取操作者显式绑定的资产。 [MCP 配置](docs/CONFIGURATION.md#4-mcp-servers-mcpjson)
- **本地工作区与可选发行配置**。当前版本以本地工作区为主，不做后台遥测；可选账号登录与跨设备共享将在后续版本开放。你的 `.kdna` 文件始终以标准 Container `0.6.0` 存在本机目录中（可通过 `iCloud Drive/AIKDNA/` 等常见文件夹同步跨设备使用），可选发行配置通过 `product.json` 独立叠加。

---

## AIKDNA 生态全景

| 产品 | 仓库 / 获取渠道 | 许可 | 账号与模型边界 | 适用场景 |
| :--- | :--- | :--- | :--- | :--- |
| **协议、CLI、Skills 与 MCP** | [`aikdna/kdna`](https://github.com/aikdna/kdna) · [`kdna-cli`](https://github.com/aikdna/kdna-cli) · [`kdna-skills`](https://github.com/aikdna/kdna-skills) · [`kdna-assets`](https://github.com/aikdna/kdna-assets) | Apache-2.0 | 纯本地，无需账号 | Container `0.6.0` 开放规范、CLI（`0.49.2`）、Skills、MCP（`0.11.0`）、白皮书 `2.2.2` 与官方示范资产 |
| **KDNA Hub 与 Homebrew Tap** | [`kdnahub.com/zh/`](https://kdnahub.com/zh/)（[`aikdna/kdna-hub`](https://github.com/aikdna/kdna-hub)）· [`aikdna/homebrew-tap`](https://github.com/aikdna/homebrew-tap) | 公开目录 / Apache-2.0 | 无需账号 | 公共 `.kdna` 判断资产目录与 macOS Homebrew Cask 官方分发源 |
| **KDNA Reader** | [`aikdna/kdna-reader`](https://github.com/aikdna/kdna-reader) · [`kdna-reader-releases`](https://github.com/aikdna/kdna-reader-releases) | **Apache-2.0**（`v0.4.1`） | 本地离线直开 | 轻量开源 `.kdna` 阅读器与 3D 双螺旋检视 |
| **KDNA Work** *（本仓）* | [`aikdna/kdna-work`](https://github.com/aikdna/kdna-work) | **Apache-2.0** | 连接所选模型服务或本机 Ollama · 本地工作区，后续开放可选 `AIKDNA ID` | 开源本地桌面 AI Agent 工作台：本地文件与 Office 交付、`.kdna` 判断库与创作工坊、聊天频道与内嵌 3D 阅读器 |

---

## 开源边界与可持续性

- **Apache-2.0 本地内核**：`.kdna` 开放格式与 KDNA Work 完整本地桌面工作台——多步 Agent 执行、真实 Office 与代码交付、只读 `.kdna` 挂载、双时态记忆、碎片笔记、飞书/Telegram/Slack/邮件聊天频道、超级助手、`.kdna` 创作工坊与内嵌 3D 阅读器——均以 `Apache-2.0` 开源，无供应商锁定，无后台遥测。
- **模型连接**：KDNA Work 直连你配置的模型服务商或本机 **Ollama**，当前开源预览版不附带免费模型额度；密钥仅保存在本机 `0600` 权限存储或系统钥匙串。
- **清晰的发行叠加层（`product.json`）**：当前版本以本地工作区为主；可选组织配置或后续的 `AIKDNA ID` 跨设备共享可通过 `product.json` / `KDNWORK_PRODUCT_JSON` 独立叠加，不限制本地开源内核。

完整说明请参阅 [`OPEN_CORE.md`](OPEN_CORE.md)。

---

## 文档导航

- [`docs/README.md`](docs/README.md) — 完整文档索引（入门、架构、协议、兼容性、治理）
- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Tauri + Python 侧车架构、模块地图、本地存储布局与安全边界
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) — `config.toml`、`fallback_model`、模型服务商 / Ollama 与环境变量指南
- [`docs/local-model-configuration.md`](docs/local-model-configuration.md) — 本地 Ollama 与自定义 OpenAI 兼容模型快速配置
- [`docs/channels/`](docs/channels/) — 免公网 IP 双向聊天频道配置指南：[飞书 / Lark](docs/channels/feishu.md)、[Telegram](docs/channels/telegram.md)、[Slack](docs/channels/slack.md) 与 [邮件](docs/channels/email.md)
- [`OPEN_CORE.md`](OPEN_CORE.md) — 开源边界、`product.json` 叠加层与可持续说明
- [`SUPPORT.md`](SUPPORT.md) — 平台支持层级（Tier 1：macOS Apple Silicon；Tier 2：社区源码构建）与边界声明
- [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) · [`TRADEMARK.md`](TRADEMARK.md) · [`UPSTREAM.md`](UPSTREAM.md) · [`LICENSE`](LICENSE) · [`NOTICE`](NOTICE)

---

## 许可与致谢

本项目采用 **[Apache License 2.0](LICENSE)** 许可协议（上游 MIT OpenWorker / `aisuite` 及第三方许可声明见 [`NOTICE`](NOTICE) 与 [`UPSTREAM.md`](UPSTREAM.md)）。商标与品牌标识使用规则见 [`TRADEMARK.md`](TRADEMARK.md)。
