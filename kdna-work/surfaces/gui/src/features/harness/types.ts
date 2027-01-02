import type { ReactNode, RefObject } from "react";
import type { TurnCheckpoint, TurnCheckpointRewindResult } from "../../api/turnCheckpoints";
import type { RestoreMode } from "../../api/turnChanges";
import type {
  Item,
  PersonalContextTrace,
  ReadTrace,
  TurnKdna,
} from "../../types";

export interface HarnessToolOutputDelta {
  toolCallId: string;
  name: string;
  stream: "stdout" | "stderr" | string;
  text: string;
}

export interface HarnessStreamSnapshot {
  text: string;
  reasoning: string;
  toolOutputs: Record<string, string>;
  version: number;
}

export interface HarnessStreamStore {
  /** Current streamed assistant text (reactive state for default rendering). */
  readonly text: string;
  /** True whenever non-empty streamed assistant text is buffered. */
  readonly hasText: boolean;
  /** Reactive scroll signal consumed by useConversationReading. */
  readonly scrollSignal: string;
  /** Imperative snapshot access for event handlers and external-store subscribers. */
  getSnapshot: () => HarnessStreamSnapshot;
  getText: () => string;
  getReasoning: () => string;
  getToolOutput: (toolCallId: string) => string;
  appendText: (delta: string) => void;
  appendReasoning: (delta: string) => void;
  appendToolOutput: (delta: HarnessToolOutputDelta) => void;
  setText: (value: string | ((prev: string) => string)) => void;
  reset: () => void;
  subscribe: (listener: () => void) => () => void;
}

export interface TranscriptCheckpointSummary {
  turn_checkpoint_id: string;
  file_count: number;
  restorable?: boolean;
}

export interface TranscriptHarnessSlots {
  /** Wraps or virtualizes the rendered transcript block list. */
  renderBlocks?: (ctx: {
    blocks: ReadonlyArray<unknown>;
    renderBlock: (index: number) => ReactNode;
  }) => ReactNode;
  /** Optional wrapper around an active TurnGroup block. */
  renderToolGroup?: (ctx: {
    turnIndex: number;
    items: ReadonlyArray<Item>;
    defaultNode: ReactNode;
    singleActivity: boolean;
    liveLabel?: string;
  }) => ReactNode;
  /** Optional wrapper or replacement for a turn's inline change bar. */
  renderTurnChangesSlot?: (ctx: {
    turnIndex: number;
    checkpoint: TranscriptCheckpointSummary;
    defaultNode: ReactNode;
  }) => ReactNode;
  /** Optional lightweight triggered-clause badge rendered on completed assistant turns. */
  renderKdnaTurnBadge?: (ctx: {
    item: Extract<Item, { kind: "assistant" }>;
    turnIndex: number;
  }) => ReactNode;
  /** Optional live tail slot rendered inside the transcript container during streaming. */
  liveSlot?: ReactNode;
}

export interface HarnessConversationContext {
  scrollRef: RefObject<HTMLDivElement>;
  stream: HarnessStreamStore;
  sessionId: string;
  workspace?: string;
  running: boolean;
  connected: boolean;
  following: boolean;
  followLatest: () => void;
  holdPosition: () => void;
  checkpoints: TurnCheckpoint[];
  checkpointsByTurn?: Record<number, TranscriptCheckpointSummary>;
  onTurnChangesRestored: (result: TurnCheckpointRewindResult, mode: RestoreMode) => void;
  onRefreshCheckpoints: () => void;
  onCompareChanges?: (checkpointId: string) => void;
  onOpenJudgment?: (judgment: TurnKdna) => void;
  onCorrectJudgment?: (payload: { kdna: TurnKdna; text: string; turnIndex: number }) => void;
  onDistillJudgment?: (payload: { text: string; turnIndex: number; ts?: number }) => void;
  onOpenCitation?: (target: {
    assetId: string;
    version?: string;
    judgmentId?: string | null;
    title?: string;
  }) => void;
  onReloadKdnaFact?: () => void;
  turnKdna?: TurnKdna | null;
  liveReadTrace?: ReadTrace | null;
  livePersonalContextTrace?: PersonalContextTrace | null;
  /** Register an imperative reveal handler invoked by App.jumpToTurn before DOM lookup. */
  registerJumpHandler: (handler: ((itemIndex: number) => boolean) | null) => void;
}
