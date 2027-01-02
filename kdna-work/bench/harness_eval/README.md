# KDNA Work Harness Evaluation Suite

A reproducible benchmark suite for measuring the reliability, efficiency, and protocol
correctness of KDNA Work's local agent execution harness across seven engineering dimensions.

## Problems Solved

Long-running local coding and judgment-assisted sessions fail in predictable ways:

- **Fragile file edits**: minor whitespace/indentation drift or partial multi-file patch failures
  corrupt workspace files or produce unactionable errors.
- **Context amnesia**: compacting 20+ turn sessions can lose the original user goal, modified
  files, open questions, or mounted `.kdna` constraints.
- **Context blowup from large tool outputs**: verbose logs or test traces exceed context budgets
  when spilled blobs lack line-range or pattern slice lookup.
- **Stalled tool loops**: repeated failing or no-op calls burn tokens without issuing a
  corrective nudge before halting.
- **Shell streaming and process cleanup**: buffered terminal output hides progress and
  cancellation can orphan grandchild processes.
- **Multi-model edge cases**: malformed tool-call JSON, parallel call ID collisions, cross-turn
  interleaved reasoning replay, output-token truncation, aborted streams, and 429 rate limits
  vary across model providers.
- **Mounted `.kdna` invariants**: judgment assets must preserve System Block #1 prompt-cache
  stability, isolate guidance in System Block #2, strip MCP `_meta` receipts before model
  exposure, and emit accurate text-free attribution.

This suite measures all seven areas directly against KDNA Work's real runtime modules
(`coworker.engine`, `coworker.harness`, `coworker.compaction`, `coworker.context_prune`,
`coworker.tools`, `coworker.providers`, `coworker.mcp.client`, and
`coworker.kdna_feedback_loop`).

## Benchmark Categories (18 Cases)

| Category | Cases | What It Measures |
| :--- | :---: | :--- |
| `multi_file_editing` | 3 | Exact replace + `EditGuard`, whitespace/CRLF tolerance & mismatch context, atomic multi-file patch rollback & diagnostics |
| `long_context_compaction` | 2 | 20+ turn compaction retention (goal, files, open questions, `.kdna` constraints), protected tool pruning, prompt-cache prefix stability |
| `oversized_spill_slice` | 2 | Oversized output spill bounds + head/tail preview, 1-based line-range & pattern slice retrieval |
| `doom_loop_brake` | 2 | Repeated-failure detection with corrective braking, no-op write & mutated failing loop detection |
| `streaming_terminal_exec` | 2 | Incremental `TOOL_OUTPUT_DELTA` streaming before completion, timeout/cancel termination with zero surviving grandchild processes |
| `multi_model_resilience` | 5 | Malformed tool-call JSON repair, parallel ID disambiguation/ordering, cross-turn thinking replay, truncation continuation + stream close + 429 backoff/fallback, provider system-merge & dual `cache_control` invariants |
| `kdna_native_attribution` | 2 | System Block #2 isolation + MCP `_meta` stripping + low overhead, compact attribution + `kdna.proposal/1.0.0` withdraw contract + compaction survival |

## Running the Suite

### Offline Deterministic Mode (`--mode mock`, Default)

Runs completely offline with zero network calls or API spend. Uses scripted deterministic
providers against real KDNA Work runtime modules and temporary workspaces.

```bash
cd kdna-work
../.venv/bin/python -m bench.harness_eval --mode mock
```

Save structured JSON and Markdown reports:

```bash
cd kdna-work
../.venv/bin/python -m bench.harness_eval --mode mock --output-dir /tmp/harness-eval-out
```

Filter by category or print JSON directly to stdout:

```bash
cd kdna-work
../.venv/bin/python -m bench.harness_eval --mode mock --category multi_file_editing --json
```

### Opt-In Live Provider Mode (`--mode live`)

Runs the deterministic harness checks plus an end-to-end live provider workspace turn using a
configured model and credentials from your local environment:

```bash
cd kdna-work
../.venv/bin/python -m bench.harness_eval --mode live --model openai:gpt-4o-mini
```

You may also set `KDNA_HARNESS_EVAL_MODEL=<provider:model>` in the environment instead of
passing `--model`.

## Evaluation Boundaries

- **Mock mode** deterministically verifies runtime harness mechanics, tool execution, shell
  process groups, provider message converters, and protocol invariants without external API
  variance. It does not measure subjective LLM reasoning quality.
- **Live mode** validates real provider transport, authentication, and end-to-end tool calling
  for the configured model; results naturally reflect live provider latency and availability.
