# KDNA Work — Runnable End-to-End Examples · 可直接复跑的多步示例

Two self-contained, multi-step agent workflows you can run straight from a fresh checkout—supporting deterministic local replay out of the box, or `--mode live` against your chosen model provider or local **Ollama**.

以下两个独立的本地多步 Agent 示例可在检出仓库后直接运行：默认支持免外部密钥的确定性本地复跑，也可传入 `--mode live` 连接你配置的模型服务或本机 **Ollama**。

| Example | `.kdna` Attached? | What It Demonstrates | Quick Command |
| :--- | :--- | :--- | :--- |
| **[01 — Local Workspace Audit & Revision](01-general-agent-workspace-audit/README.md)** | Optional (`none`) | Multi-step local project inspection, structured audit checklist, targeted code patches, explicit approval ladder (`Mode.INTERACTIVE`), and reversible turn checkpoint. | `.venv/bin/python examples/01-general-agent-workspace-audit/run_example.py` |
| **[02 — `.kdna`-Guided PR Review & Safety Brakes](02-kdna-guided-review-and-brakes/README.md)** | Read-only (`kdna-code-review-system@1.0.2`) | Read-only `.kdna` mounting via bundled `@aikdna/kdna-cli@0.49.2`, metadata-only identity responses (`<= 512 B`), out-of-domain passthrough, automatic safety-boundary routing, and multi-step PR review with verified `read_trace` provenance. | `.venv/bin/python examples/02-kdna-guided-review-and-brakes/run_example.py` |

> Looking for the screenshot-guided desktop browser walkthrough? See [`docs/examples/code-review/README.md`](../docs/examples/code-review/README.md).
>
> 如需桌面浏览器界面分步走查与截图示例，请参见 [`docs/examples/code-review/README.md`](../docs/examples/code-review/README.md)。
