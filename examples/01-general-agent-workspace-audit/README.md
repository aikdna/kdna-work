# Example 1: General Agent Workspace Audit (No `.kdna` Required) · 无 `.kdna` 通用工作区多步巡检

## English

### Why this example exists

KDNA Work does **not** require a `.kdna` file to be useful. This example proves that opening any local project folder with `judgment_selection="none"` (zero `.kdna` mounted) gives you a complete multi-step autonomous Agent workstation:

1. **Multi-step local exploration** (`list_files` + `read_file` across `README.md`, `src/config.py`, `src/loader.py`).
2. **Concrete defect discovery**:
   - **F1 (Security)**: `src/loader.py:load_report()` joins caller-supplied filenames without path containment (path traversal).
   - **F2 (Doc-vs-code drift)**: `README.md` documents `STRICT_MODE=1`, while `src/config.py` reads `ENABLE_STRICT`.
   - **F3 (Correctness)**: `src/loader.py:summarize_scores([])` crashes on an empty list.
3. **Structured deliverable + targeted code patch**: writes `AUDIT_CHECKLIST.md` and patches `src/config.py` and `src/loader.py`.
4. **Defense-in-depth approval ladder**: read tools run smoothly, while every workspace write (`write_file`, `replace_in_file`) pauses at KDNA Work's `Mode.INTERACTIVE` `WRITE_LOCAL` approval ladder before touching disk.
5. **Post-patch verification**: imports the patched workspace modules and verifies every fix passes.

### Run in one command (zero API key required)

From the repository root (after `make setup` / `bash scripts/setup_dev.sh`):

```bash
kdna-work/.venv/bin/python examples/01-general-agent-workspace-audit/run_example.py
```

### Run against a live model or local Ollama

```bash
kdna-work/.venv/bin/python examples/01-general-agent-workspace-audit/run_example.py \
  --mode live --model ollama:qwen3:8b
```

### Run in the KDNA Work Desktop GUI

1. Open **KDNA Work** and select `examples/01-general-agent-workspace-audit/sample-project` (or a copy of it) as your task workspace folder.
2. Keep the judgment picker on **None (General Agent)** — zero `.kdna` files mounted.
3. Send the prompt:
   > Inspect every file in this workspace (`README.md` and `src/`). Identify concrete security, correctness, and doc-vs-code defects. Write a structured `AUDIT_CHECKLIST.md` summarizing your findings, then apply minimal patches to fix every confirmed defect in `src/config.py` and `src/loader.py`.
4. Approve each `WRITE_LOCAL` prompt on the approval ladder and inspect the resulting diff or revert anytime from the turn checkpoint.

---

## 简体中文

### 示例目标

使用 KDNA Work **不需要**提前准备 `.kdna` 文件。本示例证明：在 `judgment_selection="none"`（零 `.kdna` 挂载）模式下打开任意本地项目目录，KDNA Work 同样是一个完整的通用开源多步自主 Agent 工作台：

1. **多步自主目录巡检**：连续调用 `list_files` 与 `read_file` 审阅 `README.md`、`src/config.py` 与 `src/loader.py`。
2. **定位 3 个真实缺陷**：
   - **F1（安全）**：`src/loader.py:load_report()` 直接拼接外部文件名，缺少目录越界校验（路径穿越漏洞）。
   - **F2（文档与代码不一致）**：`README.md` 声明环境变量为 `STRICT_MODE=1`，而 `src/config.py` 实际读取 `ENABLE_STRICT`。
   - **F3（健壮性）**：`src/loader.py:summarize_scores([])` 传入空列表会直接报错崩溃。
3. **结构化审查清单 + 精准修订补丁**：生成 `AUDIT_CHECKLIST.md` 并对 `src/config.py` 与 `src/loader.py` 落盘最小修复补丁。
4. **分级审批阶梯守护**：只读工具自动执行，所有写盘操作（`write_file`、`replace_in_file`）均在 `Mode.INTERACTIVE` 下的 `WRITE_LOCAL` 审批阶梯显式确认后才写入磁盘。
5. **补丁后自动核验**：直接加载修补后的工作区模块，验证三项缺陷全部修复。

### 一行命令复跑（免 API Key）

在仓库根目录执行（需先完成 `make setup` / `bash scripts/setup_dev.sh`）：

```bash
kdna-work/.venv/bin/python examples/01-general-agent-workspace-audit/run_example.py
```

### 使用真实模型或本机 Ollama 运行

```bash
kdna-work/.venv/bin/python examples/01-general-agent-workspace-audit/run_example.py \
  --mode live --model ollama:qwen3:8b
```

### 在 KDNA Work 桌面端界面体验

1. 打开 **KDNA Work**，将 `examples/01-general-agent-workspace-audit/sample-project`（或其副本）设为当前任务工作区目录。
2. 将判断选择器保持为**不挂载（通用 Agent）**。
3. 发送任务提示词，逐一通过审批阶梯确认写盘操作，并在轮次检查点中回看完整 Diff 或随时一键撤销。
