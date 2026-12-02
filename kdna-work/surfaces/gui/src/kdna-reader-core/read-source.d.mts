import type { ReadOutcome, ReaderSource } from "./types";

export { PUBLIC_READ_POLICY, createPublicReadHost } from "./read-host.mjs";
export function readOutcome(result: Record<string, unknown>): ReadOutcome;
export function projectUnlockObservation(
  value: unknown,
): Record<string, unknown> | null;
export function createPublicReadSource(options?: {
  policy?: Record<string, number>;
  now?: () => number;
  protectedSdk?: Record<string, unknown> | null;
}): ReaderSource<{ name?: string; bytes?: Uint8Array }>;
