# KDNA Work 3-Layer Anti-Cheat Creation Benchmark Suite

Reproducible evaluation suite for KDNA Work's Container `0.6.0` creation workflow
(`@aikdna/kdna-cli@0.47.5`), structured into three non-overlapping layers with strict
anti-cheat invariants and zero fabricated scores.

## Architecture

| Layer | Script | LLM Cost | What It Verifies |
| :--- | :--- | :---: | :--- |
| **Layer 1** | `run_layer1_deterministic.py` | `0` (CI-required) | Real `CLI 0.47.5` `validate-input` + `create` + `validate --system` + cold reopen `overview` (`32 KB` degrade) & `exact_selection` closure, live `floor_bytes` probe, Tier 1 anti-bloat restraint, 100% verbatim quote verification (+ fabricated quote rejection), 0 unbraked strong rules, 0 private-path leaks. |
| **Layer 2** | `run_layer2_blind_eval.py` | Dual-model live / `0` smoke | 4-arm creation comparison (`C0` bare / `C1` flat prompt / `C2` legacy flat `.kdna` / `C3` 0.6.0 hybrid graph) enforcing strict zero-oracle-leak (`step2.selected_ids == parse(step1.raw_output)`), out-of-scope abstention (`[]`), negative tamper rejection, and stripped/randomized heterogeneous blind judging. |
| **Layer 3** | `run_layer3_interview_discipline.py` | `0` deterministic | Cross-domain interview discipline across 4 heterogeneous domains (content writing, people management, craft/taste, software architecture): reply P95 `<= 60` Chinese chars, `<= 1` question/turn, `0` forced A/B cards, `0` redundant double confirmations, `0` book/bookshelf metaphors, and 6-dimension probe coverage advancement. |

## Strict Anti-Cheat & Honesty Rules

1. **Zero Oracle Leakage**: Every `C2` and `C3` run must read Step 1 exclusively from
   `kdna read --mode catalog` (IDs + focus only, never judgment bodies) and prove
   `step2.selected_ids == parse_selection_output(step1.raw_output, valid_catalog_ids)`.
2. **Honest Live vs Offline Separation**: Running `run_layer2_blind_eval.py --mode live`
   requires at least two distinct model families plus a third heterogeneous blind judge
   configured in environment variables; if keys are absent it fails loudly instead of
   simulating live scores. `--mode offline-smoke` verifies the real CLI pipeline,
   zero-oracle-leak invariant, and anonymization harness end-to-end while explicitly
   marking `live_llm_scores_measured: false`.

## Usage

```bash
# Layer 1 (0 LLM cost, CI-required)
kdna-work/.venv/bin/python -m bench.kdna_creation_benchmark.run_layer1_deterministic

# Layer 2 (offline harness + real CLI 0.47.5 zero-oracle-leak smoke)
kdna-work/.venv/bin/python -m bench.kdna_creation_benchmark.run_layer2_blind_eval --mode offline-smoke

# Layer 2 (live dual-model heterogeneous blind eval when provider keys are configured)
kdna-work/.venv/bin/python -m bench.kdna_creation_benchmark.run_layer2_blind_eval \
  --mode live \
  --models openai:gpt-4.1-mini anthropic:claude-sonnet-4-5 \
  --judge-model gemini:gemini-2.5-pro

# Layer 3 (4-domain interview discipline regression)
kdna-work/.venv/bin/python -m bench.kdna_creation_benchmark.run_layer3_interview_discipline
```
