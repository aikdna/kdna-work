# KDNA Work Agent Harness Architecture

## Problems Solved & Developer Experience

Long-running local engineering and judgment-assisted sessions place severe stress on an agent
runtime. KDNA Work's harness architecture addresses seven concrete runtime failure modes while
keeping `.kdna` judgment integration explicit, verifiable, and low-overhead:

1. **Precision workspace editing**: enforces read-before-write safety, tolerates minor formatting
   drift cleanly, guarantees atomic multi-file patch rollback on partial failure, and surfaces
   actionable file diagnostics after edits.
2. **Long-conversation memory continuity**: compacts multi-turn transcripts without losing the
   original user goal, modified file ledger, unresolved open questions, or active `.kdna`
   constraints, while verifying prompt-cache prefix stability.
3. **Bounded context for oversized tool output**: spills large command/file outputs to disk with
   compact inline previews and on-demand line-range or pattern slice retrieval.
4. **Loop detection and corrective braking**: detects repeated failures, alternating identical
   reads, no-op edits, and slightly-mutated failing command loops, allowing a bounded corrective
   nudge before halting cleanly.
5. **Real-time terminal streaming and clean cancellation**: streams incremental shell stdout/stderr
   chunks to surfaces via `TOOL_OUTPUT_DELTA` while terminating process groups cleanly on timeout
   or user stop.
6. **Multi-model provider resilience**: normalizes malformed tool-call JSON, parallel tool-call
   ordering and ID collisions, cross-turn thinking replay, output-token truncation continuation,
   prompt stream cleanup on abort, and transient rate-limit backoff/failover without breaking
   verified provider wire contracts.
7. **Responsive desktop review and `.kdna` feedback**: isolates live streaming deltas from
   top-level React state, supports virtualized transcripts, inline diff review with checkpoint
   rollback, and lightweight triggered-clause badges paired with read-only `kdna.proposal/1.0.0`
   export.

---

## Subsystem Boundaries & Extension Contracts

To keep `TurnEngine` (`coworker/engine.py`) and the desktop shell (`surfaces/gui/src/App.tsx`)
small and stable, runtime capabilities attach through explicit, typed extension seams with
pass-through defaults.

```mermaid
flowchart LR
  Engine["TurnEngine (coworker/engine.py)"]
  Engine --> Loop["Execution Loop & Context (coworker/harness/)"]
  Engine --> Tools["Tools & Subagents (coworker/tools/, coworker/subagents/)"]
  Engine --> Providers["Provider Resilience (coworker/providers/)"]
  Engine -. "WebSocket Events (incl. tool_output_delta)" .-> GUI["Desktop Transcript & Diff UI (surfaces/gui/src/features/harness/)"]
```

### 1. Execution Loop & Context Management (`coworker/harness/`)

`TurnEngine` accepts an optional `harness_hooks: HarnessHooks` bundle
([`protocols.py`](../coworker/harness/protocols.py), [`defaults.py`](../coworker/harness/defaults.py))
containing five runtime-checkable protocols:

- **`CompactionHook`**:
  - `enrich_compaction_context(*, messages, kdna_active, prior) -> dict[str, Any]` — invoked in
    `_compact_now` to extract supplemental structured anchors before summarizing/trimming.
  - `post_apply_outbound(*, messages, compaction_state, kdna_active) -> list[dict[str, Any]]` —
    post-processes the compacted outbound view without mutating canonical history.
  - `prune_outbound(*, messages, context_tokens, context_tokens_source, enabled)` — delegates
    stale tool-output pruning while preserving protected judgment and skill tools.
- **`ToolOutputSpillHook`**:
  - `process_tool_output(*, tool_name, tool_call_id, status, content, raw_result, spill_root, truncate_enabled, public_preview) -> Optional[SpillResult]` — centralizes oversized output truncation and spill-to-disk offloading.
- **`DoomLoopDetector`**:
  - `reset() -> None` — resets per-turn loop state at turn entry.
  - `observe(*, tool_name, tool_call_id, arguments, result, status, progressed, waiting, target, call_signature, result_fingerprint) -> Optional[DoomLoopAction]` — emits either `DoomLoopAction(kind="brake", guidance=...)` (queued via steering to let the model pivot) or `DoomLoopAction(kind="stop", ...)` (clean structured halt).
- **`PromptCacheAuditor`**:
  - `audit_request(*, model, tools, messages, stable_prefix) -> PromptCacheAuditResult` — read-only
    prefix hash verification invoked before provider dispatch to detect unintended system/tool
    prefix drift.
- **`TurnCheckpointHook`**:
  - `before_turn(*, engine, pre_turn_message_count)` / `after_turn(*, engine)` — fail-safe
    lifecycle hooks around pre-turn and post-turn workspace snapshotting.

Supporting modules: `coworker/compaction.py`, `coworker/compaction_facts.py`,
`coworker/context_prune.py`, `coworker/cache_policy.py`, `coworker/turn_checkpoints.py`,
`coworker/turn_limits.py`, `coworker/tools/spill.py`, `coworker/tools/truncate.py`,
`coworker/tools/bounded_read.py`.

### 2. Tools & Subagents (`coworker/tools/`, `coworker/subagents/`)

`TurnEngine` integrates tool execution through three lightweight contracts:

- **`ToolExecutionHooks`** ([`coworker/tools/hooks.py`](../coworker/tools/hooks.py)):
  - `post_edit_diagnostics(*, content, tool_name, arguments, workspace, enabled, project_check_enabled, project_checked_this_turn) -> DiagnosticsOutcome` — runs single-file/multi-file post-edit diagnostics and bounded project checks.
  - `on_write_succeeded(*, edit_guard, tool_name, arguments, workspace) -> None` — notifies the edit guard after a successful self-write so consecutive edits to the same file remain coherent.
- **Live tool output streaming**:
  - `EventType.TOOL_OUTPUT_DELTA` ([`coworker/events.py`](../coworker/events.py)) carries
    `{tool_call_id, name, stream, text}` chunks directly over the existing WebSocket event relay.
  - `current_tool_output_sink` (`ContextVar[Optional[Callable[[str, str], None]]]` in
    [`coworker/tools/registry.py`](../coworker/tools/registry.py)) is bound by `TurnEngine`
    during serial tool execution so executors such as `LocalExecutor` can stream live stdout/stderr
    without altering tool function signatures.
- **Subagent execution** (`coworker/tools/subagent.py`, `coworker/subagents/`): isolated
  read-only explorers and bounded worktree/directory child tasks coordinated under concurrency
  limits.

### 3. Provider Resilience Layer (`coworker/providers/`)

`TurnEngine` accepts an optional `provider_hooks: ProviderHarnessHooks`
([`coworker/providers/hooks.py`](../coworker/providers/hooks.py)):

- `prepare_outbound_messages(*, model, messages, tools, settings) -> list[dict[str, Any]]` —
  message ordering, tool-call/result pairing, and cross-turn reasoning replay hygiene before
  provider dispatch.
- `normalize_turn(turn, *, model, tools) -> AssistantTurn` — post-stream tool-call JSON repair,
  duplicate/colliding `tool_call_id` disambiguation, and consistent truncation metadata.
- `build_truncation_continuation(*, turn, model, continuation_count) -> Optional[str]` — returns a
  bounded continuation cue when `finish_reason == "length"` can safely continue, or `None` to
  surface `OutputTokenLimit`.
- `on_stream_abort(*, model, stream_iter) -> None` — deterministic iterator/HTTP cleanup when a
  stream ends early due to user cancellation.
- `current_stream_cancel` (`ContextVar[Optional[Callable[[], bool]]]`) — cancel predicate bound
  during `_astream` so providers and `ProviderRouter` backoff loops abort promptly on user Stop.

#### Preserved Wire & KDNA Invariants

All provider and runtime changes must preserve these verified invariants:

- **Single leading system message merge** for OpenAI-compatible and Ollama wire requests
  (`openai_provider._normalize_chat_history`, `ollama_provider._strip_sidecars`).
- **Dual Anthropic `cache_control` breakpoints**: System Block #1 (static host instructions) and
  System Block #2 (switchable `.kdna` judgment guidance) remain separate cached blocks plus the
  conversation tail marker (total `<= 4` breakpoints).
- **MCP `_meta` stripping**: `coworker/mcp/client.py` recursively removes `_meta` from all MCP
  `CallToolResult` content blocks before model exposure while retaining host receipts out-of-band.
- **Explicit `.kdna` authoring & proposal boundaries**: `kdna.proposal/1.0.0` exports remain
  read-only with `auto_apply_allowed: false` and `provenance.source_label: "agent_suggested"`.

### 4. Desktop Transcript & Diff UI (`surfaces/gui/src/features/harness/`)

To decouple high-frequency streaming and rich transcript controls from `App.tsx` and `api.ts`:

- **`useHarnessStreamStore`** (`features/harness/streamStore.ts`): external-store-compatible buffer
  for `assistant_delta`, `reasoning_delta`, and `tool_output_delta` events.
- **`HarnessTranscriptHost`** (`features/harness/HarnessTranscriptHost.tsx`): receives
  `HarnessConversationContext` (scroll container ref, stream store, checkpoints, restore callback,
  judgment callbacks, and `registerJumpHandler` for virtualized turn reveal) and composes optional
  `TranscriptHarnessSlots` (`renderBlocks`, `renderToolGroup`, `renderTurnChangesSlot`,
  `renderKdnaTurnBadge`, `liveSlot`) into `Transcript.tsx`.
- **`HarnessLiveStreamSlot`** (`features/harness/HarnessLiveStreamSlot.tsx`): isolated live
  streaming response surface consuming `HarnessStreamStore`.
- **`proposalApi.ts`** (`features/harness/proposalApi.ts`): modular client wrappers for
  `/v1/kdna/feedback/export-proposal`, `/v1/kdna/feedback/proposals/{id}/export-proposal`, and
  mode-aware `/v1/recovery/turn-checkpoints/{id}/preview`.

---

## Reproducible Evaluation & Baseline Measurements

Run the deterministic offline harness benchmark from `kdna-work/`:

```bash
cd kdna-work
../.venv/bin/python -m bench.harness_eval --mode mock
```

Or run an opt-in live provider smoke check alongside the deterministic suite:

```bash
cd kdna-work
../.venv/bin/python -m bench.harness_eval --mode live --model openai:gpt-4o-mini
```

### Baseline Snapshot (`--mode mock`, 18 Cases)

Measured against the pass-through default seams before subsystem upgrades:

| Category | Cases | Pass | Partial | Fail | Baseline Avg Score |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `multi_file_editing` | 3 | 0 | 2 | 1 | `0.3333` |
| `long_context_compaction` | 2 | 0 | 2 | 0 | `0.5250` |
| `oversized_spill_slice` | 2 | 0 | 1 | 1 | `0.3250` |
| `doom_loop_brake` | 2 | 0 | 1 | 1 | `0.2250` |
| `streaming_terminal_exec` | 2 | 0 | 2 | 0 | `0.4750` |
| `multi_model_resilience` | 5 | 1 | 2 | 2 | `0.2800` |
| `kdna_native_attribution` | 2 | 1 | 1 | 0 | `0.8500` |
| **Aggregate** | **18** | **2** | **11** | **5** | **`0.4000`** |

Key baseline findings verified by the suite:

- Provider wire invariants (`model_05_provider_contract_invariants`) and mounted `.kdna` System
  Block #2 + MCP `_meta` stripping (`kdna_01_zero_overhead_and_system_block2`) pass at `1.0000`.
- Primary improvement targets identified with concrete diagnostics:
  - Consecutive self-write continuity under `EditGuard`, whitespace/indentation-tolerant edits,
    actionable mismatch snippets, atomic multi-file patch rollback, and multi-file post-edit
    diagnostics.
  - Compaction retention past 40 user messages for the original user goal, unresolved open
    questions, and active `.kdna` constraints, plus protecting `kdna_read` during consumed-tool
    stripping.
  - Head+tail inline previews for truncated outputs and 1-based line-range / pattern slice
    retrieval in `read_spilled`.
  - Corrective braking before hard-stopping on repeated failures, no-op write detection, and
    slightly-mutated failing command loop detection.
  - Live `TOOL_OUTPUT_DELTA` emission from `LocalExecutor` and grandchild process cleanup on
    shell timeouts.
  - Malformed tool-call JSON repair, parallel call ID disambiguation/ordering, cross-gateway
    DeepSeek/Anthropic/Gemini reasoning replay, bounded `finish_reason="length"` continuation,
    prompt stream `.close()` cleanup on abort, and cancel-aware 429 retry/backoff.
