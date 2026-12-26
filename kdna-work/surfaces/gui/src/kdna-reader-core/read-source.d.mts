import type { ReadOutcome, ReaderSource } from "./types";

export { PUBLIC_READ_POLICY, createPublicReadHost } from "./read-host.mjs";
export {
  compactReadResult,
  COMPACT_READ_CONTRACT,
  projectAssetOverview,
  OVERVIEW_READ_CONTRACT,
} from "@aikdna/kdna-read/compact-view";
export { projectModelView, MODEL_VIEW_CONTRACT } from "@aikdna/kdna-read";
export function readOutcome(result: Record<string, unknown>): ReadOutcome;
export function projectUnlockObservation(
  value: unknown,
): Record<string, unknown> | null;
export function createPublicReadSource(options?: {
  policy?: Record<string, number>;
  now?: () => number;
  protectedSdk?: Record<string, unknown> | null;
  cryptoAdapter?: { sha256?: (bytes: Uint8Array) => Promise<Uint8Array | string> | Uint8Array | string } | null;
}): ReaderSource<{ name?: string; bytes?: Uint8Array }>;
