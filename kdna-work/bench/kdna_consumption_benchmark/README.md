# KDNA Work Real-Deliverable 4-Arm Consumption Benchmark

Reproducible true-code benchmark suite for evaluating KDNA Work's Container `0.6.0`
consumption path (`@aikdna/kdna-cli@0.47.7`, `Core 0.37.16`, `Read 0.13.10`) on
real desktop office deliverables (`.docx`, `.xlsx` with live formulas, standalone
`.html`, `.md`, runnable `.py`, and AEAD password-protected `.kdna` unlocked via
POSIX `--password-fd`).

## 4 Standard Arms

| Arm | Personal Memory | KDNA Binding | Purpose |
| :--- | :---: | :--- | :--- |
| `A0` | Off | `none` | Pure model baseline |
| `A1` | On (with conflicting team habits) | `none` | Memory-only baseline (exposes habit drift) |
| `B1` | On | Single domain `.kdna` (`MODE_SELECTED`; AEAD encrypted on `H3`) | Single-asset + encrypted parity |
| `B2` | On | Multi-asset `MODE_AUTO` (dual-asset `[A1]+[A2]` on `H5`, abstention on `H6`) | Full routing, isolation & abstention |

## 4 Hard Evaluation Gates

1. **Single Final Commit**: Holdout refuses dirty trees (`git status --porcelain` must be empty); all arms & models run on the exact same `HEAD` SHA.
2. **Heterogeneous Blind Judge**: Judge model must belong to a third distinct model family; all arm labels (`A0/A1/B1/B2`), model names, and telemetry are stripped and candidate order is randomized before judging.
3. **>=2 Model Families**: Holdout requires at least two distinct model families (e.g. DeepSeek + Google Gemini, judged blindly by Anthropic Claude).
4. **End-to-End Real User Latency & Cost**: Reports P50/P95 wall-clock E2E latency, first-feedback latency, sub-stage `*_ms` breakdown (`kdna_routing_ms`, `kdna_read_ms`, `llm_ms`, `tool_ms`, `review_ms`), tokens, and estimated USD cost.

## Usage

```bash
# Offline local verification (builds all Container 0.6.0 assets + runs pre/post ablation)
kdna-work/.venv/bin/python -m bench.kdna_consumption_benchmark.run_benchmark \
  --smoke-local --output-dir /tmp/kdna-bench-smoke

# Official Holdout run on a clean commit (API keys resolved from env or --use-pass in memory)
kdna-work/.venv/bin/python -m bench.kdna_consumption_benchmark.run_benchmark \
  --split holdout \
  --models deepseek:deepseek-chat gemini:gemini-3.1-flash-lite \
  --judge-model openrouter:anthropic/claude-sonnet-4.6 \
  --use-pass \
  --output-dir /path/to/scratch/bench-out
```
