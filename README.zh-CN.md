<div align="center">
  <img src="brand/svg-sources/kdnawork-logo-full.svg" width="64" height="64" alt="KDNA Work" />
  <h1>KDNA Work</h1>
  <p><strong>Apache-2.0、本地优先、零登录的通用开源桌面 AI Agent 工作台——不挂 <code>.kdna</code> 也能扎实完成多步自主工作，同时永久免费支持只读挂载与消费任意用户导入的 <a href="https://github.com/aikdna/kdna"><code>.kdna</code></a> 判断资产，直连所选模型服务商或本地 Ollama。</strong></p>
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

> **macOS Apple Silicon（`v0.3.1` 公开预览版，已通过 Apple 公证）：** 复制上方一行 Homebrew 即可安装，或下载 [DMG 直链](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg)（[SHA-256](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg.sha256)），直接运行 [2 个多步端到端示例](examples/README.md)，前往 [KDNA Hub](https://kdnahub.com/zh/) 浏览现成 `.kdna` 判断资产，或在主协议仓 [`aikdna/kdna`](https://github.com/aikdna/kdna) 查阅 Container `0.6.0` 开放规范。Linux / 源码启动见[从源码运行](#从源码运行)。

<p align="center">
  <img src="docs/assets/kdnawork-v020-preview.gif" width="960" alt="KDNA Work v0.2.0 实机界面：Work 模式本地挂载 .kdna、判断库与 Creation Studio 创作工坊（本地模式，免登录）" />
  <br />
  <sub><code>KDNA Work v0.2.0</code> 真实界面录屏（12 秒循环，本地模式零登录）：本地挂载 <code>code-review-system v1.0.2</code> → 判断库 → Creation Studio 创作工坊。</sub>
</p>

接入你配置的模型服务商或本机 **Ollama**（零后台云端心跳、单机免登录、**无需先准备 `.kdna`**），打开任意本地文件夹即可开展多步自主工作。当你需要用明确的专业标准或个人边界来约束任务时，可永久免费以只读方式导入并挂载任意 [`.kdna`](https://github.com/aikdna/kdna) 判断文件——无论是 [KDNA Hub](https://kdnahub.com/zh/) 的公开资产、本机创作工坊产出的草案，还是从上游 AIKDNA 导出的个人 `.kdna` 文件。Work 会按需加载相关判断、安全熔断刹车（`F-01`）与有界元信息（`F-02`），并保留每一步决策的原文出处回溯。

---

KDNA Work 源于吴恩达（Andrew Ng）团队以 MIT 开源的 OpenWorker `0.1.7`。独立分叉后的 120 天里，私有开发主线累计纳入 2,153 次提交。以 2026 年 12 月 2 日公开的源码为准，忽略空白变化后，核心源码中 **82.1%** 的行相对冻结上游为新增或改写，**17.9%** 保留了上游文本。这段开发把 `.kdna` 判断文件的精确选读与溯源、项目协作和成果回溯带进桌面工作流程。感谢 OpenWorker 和 aisuite 的贡献。 [分叉沿革与复算规则](docs/source-history.md) · [上游出处](UPSTREAM.md) · [第三方声明](NOTICE)

## 在 macOS 上安装

KDNA Work `0.3.1`（以及 `1.0` 之前发布的版本）均为**公开预览版**。DMG 已通过 Apple 公证，使用 Apple 向 **Gaoqing Shang Goutong (Shenzhen) Technology Co., Ltd.** 签发的 Developer ID Application 证书签名。

**方式一：Homebrew Cask 一行安装（推荐）**

```bash
brew tap aikdna/tap && brew install --cask kdna-work
```

**方式二：DMG 直链 + SHA-256 校验安装**

把 Apple 芯片版 DMG（[高速镜像 dl.aikdna.com](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg) · [GitHub Releases](https://github.com/aikdna/kdna-work/releases/tag/v0.3.1)）和对应的 [`.dmg.sha256`](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg.sha256) 校验文件保存到同一个空文件夹，在该文件夹打开终端运行以下命令：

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

### 可直接复跑的多步端到端示例

以下两个独立示例开箱支持免 API Key 的本机确定性复跑，也支持传入 `--mode live` 直连你的模型服务或本地 Ollama：

1. **[示例 1 — 无 `.kdna` 通用工作区多步巡检与补丁修订](examples/01-general-agent-workspace-audit/README.md)**：在不挂载任何 `.kdna` 文件的情况下打开本机项目目录，自主完成多步代码与文档巡检、生成结构化审查清单与修订补丁，全程经由显式审批阶梯确认并落盘可回滚的轮次检查点。
2. **[示例 2 — 挂载 `.kdna` 引导多步代码审查与 `F-01/F-02` 熔断实证](examples/02-kdna-guided-review-and-brakes/README.md)**：只读挂载仓库自带的公开 `kdna-code-review-system`（`1.0.2`），经由 `kdna@0.49.1` 实证 `F-02` 三态零条目路由（`asset_metadata_only` vs `out_of_domain`）与 `F-01` 安全熔断拦截，并产出带完整 `read_trace` 出处校验的审查报告。

查看全部示例索引 [`examples/README.md`](examples/README.md)，或体验桌面端交互式走查：[复开一份带判断出处的审查记录](docs/examples/code-review/README.md#简体中文)。

[![在 KDNA Work 里复开 Markdown 审查记录，会话中保留本轮判断出处](docs/examples/code-review/reopened-work-file.png)](docs/examples/code-review/README.md#简体中文)

## 为什么做 KDNA Work

KDNA Work 把 AI 执行、本地文件和项目沟通放在同一个工作区。

1. **沉淀你自己的选择、品味与边界，并全程可溯源**：把真实工作与反复修改中长出来的选择、品味与停手边界，编译为开放便携的 [`.kdna`](https://github.com/aikdna/kdna) 判断作品（Container `0.6.0`）；需要复用团队或他人标准时，也可按需挂入。每次产出都清楚标明**哪一条判断、适用条件或边界具体影响了哪句话、哪项建议或哪个数值**。初次使用也无需先备好 `.kdna`——打开一个本地文件夹直接开工，让标准在真实工作里自然成型。
2. **本地优先，免账号，直连所选模型服务**。会话、设置和工作文件保存在本机。可连接你配置的模型服务商或使用本机 **Ollama**（当前不捆绑免费模型额度）。调用已连接的在线服务时会使用网络。
3. **交付可改可复开的成品与纵深安全**。直接读写 **Word（`.docx`）**、**Excel（`.xlsx`，保留原公式与版式）**、PowerPoint（`.pptx`）、代码与项目目录，并配备逐轮检查点与撤销、分级审批、硬底线命令保护、可选容器执行和 Git worktree 任务隔离。

---

## 核心能力一览

- **判断库与创作工坊**。打开、创作、核对和修订容器格式为 `0.6.0` 的 `.kdna` 判断作品——支持从本机离线 Whisper 语音访谈、本地文件夹/文档/Git 记录、历史任务会话或既有 `.kdna` 文件出发。发布前支持字段级 `kdna diff` 对比、内嵌 3D 阅读器实时预览，以及「裸模型 vs 挂入 `.kdna`」并排沙盒试跑。
- **永久免费只读挂载与消费任意 `.kdna` 文件**。支持以严格只读方式导入并挂载任意用户提供的 `.kdna` 判断文件——包括 KDNA Hub 公开资产、本机创作工坊产物或从上游 AIKDNA 导出的个人 `.kdna` 文件（遵循统一容量边界：客户端单文件上限 `16 MiB`、加密包体上限 `24 MiB`、内部解压防炸弹硬上限 `64 MiB`）。按需加载内置 `F-01` 安全熔断、`F-02` 三态零条目路由（`asset_metadata_only` vs `out_of_domain`）与完整引用校验（`read_trace`）；所有已挂载文件在执行期保持严格只读，任何修订提案都必须经人工审阅 `kdna diff` 后方可执行。
- **项目协作**。超级助手与项目负责人启动项目，由负责人向专员和复核成员派单。成员会话显示收发消息和可展开的执行过程。项目面板汇集团队分工、进展和成果。
- **本地工具、聊天频道与检查点**。处理文件、运行获准的命令、安排定时任务、接入免公网 IP 的双向聊天频道（飞书/Lark、Telegram、Slack、邮件），并通过逐轮检查点回看或撤销工作区变更。 [操作风险规则](kdna-work/coworker/risk.py) · [任务工作树隔离](docs/task-worktree-isolation-1.md)
- **桌面运行时和 MCP**。内置基于 Node.js 22 LTS 的 KDNA Core `0.39.1`、Read `0.15.1` 和 CLI `0.49.1`（Container `0.6.0`）。可选的文件绑定 KDNA MCP 服务（`@aikdna/kdna-mcp-server@0.10.3`，精简 4 工具面：`kdna.catalog`、`kdna.read`、`kdna.diff`、`kdna.propose`，同时兼容 `0.8.11`–`0.9.3`）独立安装，只读取操作者显式绑定的资产。 [MCP 配置](docs/CONFIGURATION.md#4-mcp-servers-mcpjson)
- **开源发行版与本地文件流转**。随附的 `product.json` 默认关闭云端账号登录（`cloudIdentity.enabled: false`），且零后台云端心跳。你的 `.kdna` 文件始终作为标准 Container `0.6.0` 文件保存在本机目录中（可通过标准文件夹同步如 `iCloud Drive/AIKDNA/` 跨设备使用），可选发行配置通过 `product.json` 独立叠加。

---

## AIKDNA 生态全景

| 产品 | 仓库 / 获取渠道 | 许可 | 账号与模型边界 | 适用场景 |
| :--- | :--- | :--- | :--- | :--- |
| **协议、CLI、Skills 与 MCP** | [`aikdna/kdna`](https://github.com/aikdna/kdna) · [`kdna-cli`](https://github.com/aikdna/kdna-cli) · [`kdna-skills`](https://github.com/aikdna/kdna-skills) · [`kdna-assets`](https://github.com/aikdna/kdna-assets) | Apache-2.0 | 永久免账号（100% 本地） | Container `0.6.0` 开放规范、CLI（`0.49.1`）、Skills、MCP（`0.10.3`）、白皮书 `2.2.2` 与官方示范资产 |
| **KDNA Hub 与 Homebrew Tap** | [`kdnahub.com/zh/`](https://kdnahub.com/zh/)（[`aikdna/kdna-hub`](https://github.com/aikdna/kdna-hub)）· [`aikdna/homebrew-tap`](https://github.com/aikdna/homebrew-tap) | 公开目录 / Apache-2.0 | 永久免账号 | 公共 `.kdna` 判断资产索引目录与 macOS Homebrew Cask 官方分发源 |
| **KDNA Reader** | [`aikdna/kdna-reader-releases`](https://github.com/aikdna/kdna-reader-releases) | 免费 macOS 二进制（`v0.4.0`） | 本地阅读零登录 | 原生 `.kdna` 阅读与 3D 双螺旋检视 |
| **KDNA Work** *（本仓）* | [`aikdna/kdna-work`](https://github.com/aikdna/kdna-work) | **Apache-2.0** | 支持接入自有模型服务或本机 Ollama · 单机免登录；可选 `AIKDNA ID` 用于权限控制与跨设备共享 | 通用开源本地桌面 AI Agent 工作台（不挂 `.kdna` 亦可独立运行）、永久免费只读挂载与消费任意 `.kdna` 文件、聊天频道、`.kdna` 创作工坊与内嵌 3D 阅读器 |

---

## 开源边界与可持续性

- **本地开源内核永不锁定（`Apache-2.0`）**：`.kdna` 开放格式与 KDNA Work 完整本地桌面工作台——包括无 `.kdna` 通用多步 Agent 执行、真实文件交付、永久免费只读挂载与消费任意用户导入的 `.kdna` 文件、双时态记忆、碎片笔记、飞书/Telegram/Slack/邮件聊天频道、超级助手、`.kdna` 创作工坊与内嵌 3D 阅读器——持续以 `Apache-2.0` 开源、零供应商锁定；单机使用无需注册账号，且**零后台云端心跳**。
- **`0.3.1` 公开预览版边界收束说明**：个人 `Soul KDNA` 长期养成与跨端端到端加密主权归位上游 **AIKDNA**；`KDNA Work` 聚焦成为不挂 `.kdna` 也同样过硬的通用开源 Agent 工作台，同时永久免费保留对任意用户导入 `.kdna` 文件（含从 AIKDNA 导出的个人 `.kdna`）的只读挂载与消费能力。
- **模型连接**：KDNA Work 直连你配置的模型服务商或本机 **Ollama**，当前不捆绑免费 LLM 额度；模型密钥仅存于本机 `0600` 权限存储 / 系统钥匙串。
- **清晰的发行叠加层（`product.json`）与可选 `AIKDNA ID`**：官方开源构建默认以 `cloudIdentity.enabled: false`（默认关闭云端登录入口）发布，单机 100% 本地运行。可选的组织或跨设备发行配置可通过 `product.json` / `KDNWORK_PRODUCT_JSON` 独立叠加——其中 **`AIKDNA ID`** 仅用于**权限控制与跨设备信息共享**——绝不封闭或改动本地开源内核。

完整说明请参阅 [`OPEN_CORE.md`](OPEN_CORE.md)。

---

## 文档导航

- [`docs/README.md`](docs/README.md) — 完整文档索引（入门、架构、协议、兼容性、治理）
- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Tauri + Python 侧车架构、模块地图、本地存储布局与本地/云端安全边界
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) — `config.toml`、`fallback_model`、模型服务商 / Ollama 与环境变量权威指南
- [`docs/local-model-configuration.md`](docs/local-model-configuration.md) — 本地 Ollama 与自定义 OpenAI 兼容模型快速配置
- [`docs/channels/`](docs/channels/) — 免公网 IP 双向聊天频道配置指南：[飞书 / Lark](docs/channels/feishu.md)、[Telegram](docs/channels/telegram.md)、[Slack](docs/channels/slack.md) 与 [邮件](docs/channels/email.md)
- [`OPEN_CORE.md`](OPEN_CORE.md) — 透明的开闭源边界、`product.json` 叠加层与商业可持续说明
- [`SUPPORT.md`](SUPPORT.md) — 平台支持层级（Tier 1：macOS Apple Silicon；Tier 2：社区源码构建）与边界声明
- [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) · [`TRADEMARK.md`](TRADEMARK.md) · [`UPSTREAM.md`](UPSTREAM.md) · [`LICENSE`](LICENSE) · [`NOTICE`](NOTICE)

---

## 许可与致谢

本项目采用 **[Apache License 2.0](LICENSE)** 许可协议（上游 MIT OpenWorker / `aisuite` 及第三方许可声明见 [`NOTICE`](NOTICE) 与 [`UPSTREAM.md`](UPSTREAM.md)）。商标与品牌标识使用规则见 [`TRADEMARK.md`](TRADEMARK.md)。
