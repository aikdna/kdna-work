# Example 1: Local Workspace Audit & Revision · 本地工作区多步巡检与修订

## English

### Overview

This example runs a complete multi-step local workspace workflow in KDNA Work using `judgment_selection="none"`:

1. **Multi-step local inspection** (`list_files` + `read_file` across `README.md`, `src/config.py`, and `src/loader.py`).
2. **Concrete defect discovery**:
   - **F1 (Security)**: `src/loader.py:load_report()` joins caller-supplied filenames without path containment (path traversal).
   - **F2 (Doc-vs-code drift)**: `README.md` documents `STRICT_MODE=1`, while `src/config.py` reads `ENABLE_STRICT`.
   - **F3 (Correctness)**: `src/loader.py:summarize_scores([])` crashes on an empty list.
3. **Structured deliverable & minimal code patches**: writes `AUDIT_CHECKLIST.md` and patches `src/config.py` and `src/loader.py`.
4. **Explicit approval ladder & turn checkpoint**: read tools run smoothly, while every workspace write (`write_file`, `replace_in_file`) pauses at KDNA Work's `Mode.INTERACTIVE` `WRITE_LOCAL` approval ladder and records a reversible turn checkpoint inside an isolated temporary state directory.
5. **Post-patch verification**: imports the patched workspace modules and verifies every fix passes.

### Run in one command (local replay)

From the repository root (after `make setup` / `bash scripts/setup_dev.sh`):

```bash
.venv/bin/python examples/01-general-agent-workspace-audit/run_example.py
```

### Run against a live model or local Ollama

```bash
.venv/bin/python examples/01-general-agent-workspace-audit/run_example.py \
  --mode live --model ollama:qwen3:8b
```

### Run in the KDNA Work Desktop GUI

1. Open **KDNA Work** and select `examples/01-general-agent-workspace-audit/sample-project` (or a copy of it) as your task workspace folder.
2. Keep the judgment picker set to **None**.
3. Send the prompt:
   > Inspect every file in this workspace (`README.md` and `src/`). Identify concrete security, correctness, and doc-vs-code defects. Write a structured `AUDIT_CHECKLIST.md` summarizing your findings, then apply minimal patches to fix every confirmed defect in `src/config.py` and `src/loader.py`.
4. Approve each `WRITE_LOCAL` prompt on the approval ladder and inspect the resulting diff or revert anytime from the turn checkpoint.

---

## 简体中文

### 示例概述

本示例展示如何在 KDNA Work 中直接打开本地项目目录（`judgment_selection="none"`）完成多步自主工作：

1. **多步目录巡检**：连续调用 `list_files` 与 `read_file` 审阅 `README.md`、`src/config.py` 与 `src/loader.py`。
2. **定位 3 个真实缺陷**：
   - **F1（安全）**：`src/loader.py:load_report()` 直接拼接外部文件名，缺少目录越界校验（路径穿越漏洞）。
   - **F2（文档与代码不一致）**：`README.md` 声明环境变量为 `STRICT_MODE=1`，而 `src/config.py` 实际读取 `ENABLE_STRICT`。
   - **F3（健壮性）**：`src/loader.py:summarize_scores([])` 传入空列表会报错崩溃。
3. **结构化审查清单 + 最小修复补丁**：生成 `AUDIT_CHECKLIST.md`，并对 `src/config.py` 与 `src/loader.py` 落盘精准补丁。
4. **分级审批阶梯与可回滚检查点**：只读工具直接执行，所有写盘操作（`write_file`、`replace_in_file`）均在 `Mode.INTERACTIVE` 下的 `WRITE_LOCAL` 审批阶梯显式确认后才写入磁盘，并在隔离的临时状态目录中记录轮次检查点。
5. **补丁后自动核验**：直接加载修补后的工作区模块，验证三项缺陷全部修复。

### 一行命令复跑（免外部密钥）

在仓库根目录执行（需先完成 `make setup` / `bash scripts/setup_dev.sh`）：

```bash
.venv/bin/python examples/01-general-agent-workspace-audit/run_example.py
```

### 使用真实模型或本机 Ollama 运行

```bash
.venv/bin/python examples/01-general-agent-workspace-audit/run_example.py \
  --mode live --model ollama:qwen3:8b
```

### 在 KDNA Work 桌面端界面体验

1. 打开 **KDNA Work**，将 `examples/01-general-agent-workspace-audit/sample-project`（或其副本）设为当前任务工作区目录。
2. 在判断选择器中选择**无判断文件**。
3. 发送任务提示词，逐一通过审批阶梯确认写盘操作，并在轮次检查点中回看完整 Diff 或随时一键撤销。
