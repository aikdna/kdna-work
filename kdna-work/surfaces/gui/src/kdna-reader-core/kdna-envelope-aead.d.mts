import type { UnlockAadContext, UnlockObservation, UnlockSlotInfo } from "./types";

export class EnvelopeError extends Error {
  readonly code: string;
  readonly field?: string;
  constructor(code: string, message: string, field?: string);
}

export function bytesToBase64(bytes: Uint8Array): string;
export function validateEnvelope(
  envelope: Record<string, unknown>,
  options?: { slotIndex?: number },
): { slot: Record<string, unknown>; selection: UnlockSlotInfo };
export function deriveKek(
  password: string,
  slot: Record<string, unknown>,
  options?: { capabilities?: { argon2id: boolean } },
): Promise<Uint8Array>;
export function unlockPayload(params: {
  envelope: Record<string, unknown> | Uint8Array | ArrayBuffer;
  password: string;
  context?: UnlockAadContext | Record<string, unknown> | null;
  aad?: string;
  slotIndex?: number;
  capabilities?: { argon2id: boolean };
  now?: () => number;
}): Promise<{ plaintext: Uint8Array; observation: UnlockObservation }>;
export function decodeEnvelopeCbor(bytes: Uint8Array): Record<string, unknown>;
