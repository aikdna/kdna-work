# KDNA Work — Runnable End-to-End Examples · 可直接复跑的端到端示例

Two self-contained, multi-step autonomous agent workflows you can run straight from a fresh checkout—no API key required for deterministic local replay, and optional `--mode live` to run against your own model provider or local **Ollama**.

以下两个独立的多步自主工作端到端示例可在检出仓库后直接运行：默认开箱支持免 API Key 的本机确定性复跑，也可传入 `--mode live` 直连你配置的模型服务或本机 **Ollama**。

| Example | `.kdna` Mounted? | What It Proves | Quick Command |
| :--- | :--- | :--- | :--- |
| **[01 — General Agent Workspace Audit](01-general-agent-workspace-audit/README.md)** | **None** (`judgment_selection="none"`) | KDNA Work is a rock-solid general open-source Agent workstation even without `.kdna`: multi-step file inspection, structured audit checklist, targeted code patch, explicit approval ladder (`Mode.INTERACTIVE`), and reversible turn checkpoint. | `kdna-work/.venv/bin/python examples/01-general-agent-workspace-audit/run_example.py` |
| **[02 — `.kdna`-Guided PR Review & `F-01/F-02` Safety Brakes](02-kdna-guided-review-and-brakes/README.md)** | **Read-only** (`kdna-code-review-system@1.0.2`) | Read-only `.kdna` mounting via bundled `@aikdna/kdna-cli@0.49.1`, `F-02` tri-state zero-entry routing (`asset_metadata_only` `<= 512 B` vs `out_of_domain`), `F-01` safety circuit-breaker interception, and multi-step `.kdna`-guided review with verified `read_trace` provenance. | `kdna-work/.venv/bin/python examples/02-kdna-guided-review-and-brakes/run_example.py` |

> Looking for the screenshot-guided desktop browser walkthrough? See [`docs/examples/code-review/README.md`](../docs/examples/code-review/README.md).
>
> 如需桌面浏览器界面分步走查与截图示例，请参见 [`docs/examples/code-review/README.md`](../docs/examples/code-review/README.md)。
