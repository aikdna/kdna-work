<div align="center">
  <img src="brand/svg-sources/kdnawork-logo-full.svg" width="84" height="84" alt="KDNA Work" />
  <h1>KDNA Work</h1>
  <p><strong>开源、本地优先的桌面 AI 工作站 —— 基于 <code>.kdna</code> 判断文件驱动，自带模型、免登录即用。</strong></p>
  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="License: Apache-2.0" /></a>
    <a href="https://github.com/aikdna/kdna"><img src="https://img.shields.io/badge/.kdna%20Container-0.6.0-1f6feb.svg" alt=".kdna Container 0.6.0" /></a>
    <a href="https://github.com/aikdna/kdna-work/releases"><img src="https://img.shields.io/badge/macOS-Apple%20Silicon-black.svg" alt="macOS Apple Silicon" /></a>
    <a href="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml"><img src="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  </p>
  <p>
    <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="https://aikdna.cn">中文官网</a> · <a href="ARCHITECTURE.md">系统架构</a> · <a href="OPEN_CORE.md">开源边界</a> · <a href="docs/CONFIGURATION.md">配置文档</a>
  </p>
</div>

---

<!--
  首发 60 秒演示视频占位（16:9 静音循环 MP4 / 高帧率 GIF）：
  0:00-0:15：冷启动 -> 点击「跳过登录 / 本地开始」-> 拖入含真实财务 Excel 与说明的文件夹。
  0:15-0:35：挂载 `.kdna` 判断文件 -> 直观查看哪一条专业判断改变了哪一句话或哪项数值。
  0:35-0:50：交付保公式/保版式的 Word 与 Excel -> 指着一处定点修改 -> 次日冷重开原项目续办。
  0:50-1:00：同一份 `.kdna` 在 KDNA Reader / CLI / 手机端 `aikdna`（内测中）无缝互通。
-->
> **60 秒实战演示** *（随首个正式公证公开发行版上传至 [GitHub Releases](https://github.com/aikdna/kdna-work/releases)）*

---

## 为什么做 KDNA Work

大多数桌面 AI 工具只是聊天套壳：换一轮对话就忘掉你的专业标准，产出还得自己复制粘贴回文档。**KDNA Work** 围绕三件事重新设计桌面执行：

1. **可溯源的判断驱动执行**：挂载开放便携的 [`.kdna`](https://github.com/aikdna/kdna) 判断文件来约束交付标准，并让你清楚看见**哪一条专业取舍具体改变了哪句话、哪项建议或哪个数值**。初次使用也无需先有 `.kdna`——从一句要求和一个本地文件夹即可直接开工。
2. **本地优先、可选登录、自带模型**：采用轻量 **Tauri v2（Rust）** 桌面壳 + 本地 **Python FastAPI** 运行时。欢迎页可直接**跳过登录**在本机独立使用，无后台云端心跳（Zero Heartbeat）。接入你自己的 **OpenAI、Anthropic、Google Gemini、DeepSeek、Kimi、Qwen、MiniMax、Mistral、xAI、Together、Fireworks、OpenRouter** API Key，或直连本机 **Ollama**。*（当前版本不附带免费 LLM 额度，也不售卖 token。）*
3. **交付可改可复开的真实成品**：直接读写 **Word（`.docx`）**、**Excel（`.xlsx`，保留原公式与版式）**、代码与项目目录；内置分级审批阶梯、动作级命令绑定、不可绕过硬底线、Git worktree 任务隔离，以及冷重开草稿与历史文件回溯。

---

## 30 秒快速上手

### 方式一：下载 macOS 安装包（Apple Silicon，免登录即用）

1. 前往 **[GitHub Releases](https://github.com/aikdna/kdna-work/releases/latest)** 下载签发公证的 macOS `.dmg`。
2. 拖入 `应用程序（Applications）` 并打开。
3. 在欢迎页点击**跳过登录 / 本地开始**（无需注册账号）。
4. 在**设置**中填入你的模型 API Key（或选择本机 **Ollama**），拖入文件夹即可开始真实工作。

### 方式二：从源码运行

环境要求：**Python 3.10–3.13**、**Node.js 20+**，以及 **Rust**（经 [rustup](https://rustup.rs/) 安装，用于启动原生 Tauri v2 桌面窗口）。

```bash
git clone https://github.com/aikdna/kdna-work.git
cd kdna-work

# 1. 一键初始化 Python 虚拟环境、依赖与工具链检查
make setup

# 2. 启动本地 FastAPI 侧车服务（默认 http://127.0.0.1:8765）
make server

# 3. 另开终端启动 Tauri v2 桌面壳（或浏览器模式）
cd kdna-work/surfaces/gui
npm install
npm run tauri dev      # 原生 Tauri v2 桌面窗口
# npm run dev          # 或纯浏览器 Vite 界面（无需 Rust）
```

详细配置项（`config.toml`、本地 Ollama、环境变量 `KDNWORK_AUTH_MODE` / `COWORKER_STATE_DIR` 等）见 [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md)。

---

## 核心能力一览

- **通用桌面执行引擎**：本地文件与终端工具、Word/Excel 原位定点编辑、联网研究、人机协同共享浏览器（`docs/shared-browser-session-1.md`）、定时/事件驱动例行任务（Routine），以及 25+ 本地凭据连接器与任意 [MCP](https://modelcontextprotocol.io/) 工具接入。
- **内置 `.kdna` 创作工作台与阅读器**：在工作区内直接完成资料提取、访谈补齐、结构校验与 `.kdna` 打包，并通过随仓开源的 `kdna-reader-core` 直接浏览 3D 双螺旋拓扑及本地口令解锁。
- **纵深安全边界**：仅监听本机回环地址并校验单次启动令牌、严格 Host/Origin 校验、沙盒化产物预览流、不可绕过硬底线（`coworker/risk.py`）、可选 Docker/Podman 容器隔离，以及任务级 Git worktree 隔离（`docs/task-worktree-isolation-1.md`）。

---

## AIKDNA 生态全景

| 产品 | 仓库 / 获取渠道 | 许可 | 账号与模型边界 | 适用场景 |
| :--- | :--- | :--- | :--- | :--- |
| **协议、CLI、Skills 与 MCP** | [`aikdna/kdna`](https://github.com/aikdna/kdna) · [`kdna-cli`](https://github.com/aikdna/kdna-cli) · [`kdna-skills`](https://github.com/aikdna/kdna-skills) · [`kdna-assets`](https://github.com/aikdna/kdna-assets) | Apache-2.0 | 永久免账号（100% 本地） | 开发者、CI 流水线及 Claude Code / Cursor / Codex 等 Agent 创作与加载 `.kdna` |
| **KDNA Reader** | [`aikdna/kdna-reader-releases`](https://github.com/aikdna/kdna-reader-releases) | 免费 macOS 二进制 | 本地阅读零登录；可选 `KDNA ID` 开启多标签页对照 | `6.5 MB` 极速零配置 `.kdna` 阅读与 3D 双螺旋检视 |
| **KDNA Work** *（本仓）* | [`aikdna/kdna-work`](https://github.com/aikdna/kdna-work) | **Apache-2.0** | **自带模型** · 单机可跳过登录；跨设备与权限能力使用 `KDNA ID` | 全开源本地桌面 AI 工作站：真实文件交付、`.kdna` 创作与内嵌阅读 |
| **`aikdna` 手机端（iOS）** | *内部 TestFlight 测试中* | 商业闭源 | 本机阅读免费；跨设备配对使用 `KDNA ID` | 随手语音/文字记录、移动端 `.kdna` 创作，以及远程指挥桌面端 KDNA Work |

---

## 开源边界与可持续性

- **本地开源内核永不锁定（`Apache-2.0`）**：`.kdna` 开放格式与 KDNA Work 本地桌面端持续以 `Apache-2.0` 开源、零供应商锁定；单机使用无需注册账号，且零后台云端心跳。
- **自带模型**：当前版本不附带免费 LLM 额度，也不售卖 token——直接接入你自己的模型 API Key 或本机 Ollama。
- **可选 `KDNA ID` 与生态服务**：单机工作无需账号；**`KDNA ID`** 作为**权限控制与跨设备信息共享基础设施**，用于手机端 `aikdna` 配对、跨设备远程派活及后续跨设备共享能力。商业手机端与可选生态服务独立演进，绝不封闭本地开源使用。

完整说明请参阅 [`OPEN_CORE.md`](OPEN_CORE.md)。

---

## 文档导航

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Tauri v2 + Python 侧车架构、本地存储布局与本地/云端边界
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) — `config.toml`、自带模型 / Ollama 与环境变量权威指南
- [`docs/local-model-configuration.md`](docs/local-model-configuration.md) — 本地 Ollama 与自定义 OpenAI 兼容模型快速配置
- [`OPEN_CORE.md`](OPEN_CORE.md) — 透明的开闭源边界与商业可持续说明
- [`SUPPORT.md`](SUPPORT.md) — 平台支持层级（Tier 1：macOS Apple Silicon；Tier 2：社区源码构建）与边界声明
- [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) · [`TRADEMARK.md`](TRADEMARK.md) · [`UPSTREAM.md`](UPSTREAM.md) · [`LICENSE`](LICENSE) · [`NOTICE`](NOTICE)

---

## 许可与致谢

本项目采用 **[Apache License 2.0](LICENSE)** 许可协议（上游 MIT OpenWorker / `aisuite` 及第三方许可声明见 [`NOTICE`](NOTICE) 与 [`UPSTREAM.md`](UPSTREAM.md)）。商标与品牌标识使用规则见 [`TRADEMARK.md`](TRADEMARK.md)。
