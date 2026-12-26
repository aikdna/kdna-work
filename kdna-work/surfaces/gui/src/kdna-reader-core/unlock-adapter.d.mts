import type {
  UnlockAadContext,
  UnlockInspection,
  UnlockObservation,
} from "./types";

export const MAX_MEMBER_UNCOMPRESSED_BYTES: number;
export const MAX_ARCHIVE_UNCOMPRESSED_BYTES: number;
export const MAX_ENVELOPE_CBOR_BYTES: number;

export function isContainerBytes(bytes: unknown): bytes is Uint8Array;
export function decodeEnvelopeCbor(bytes: Uint8Array): Record<string, unknown>;
export function unlockPayload(params: {
  envelope: Record<string, unknown> | Uint8Array | ArrayBuffer;
  password: string;
  context?: UnlockAadContext | Record<string, unknown> | null;
  aad?: string;
  slotIndex?: number;
  capabilities?: { argon2id: boolean };
  now?: () => number;
}): Promise<{ plaintext: Uint8Array; observation: UnlockObservation }>;
export function readContainerMembers(bytes: Uint8Array): Map<string, Uint8Array>;
export function locateProtectedEntry(bytes: Uint8Array): {
  envelopeBytes: Uint8Array;
  manifest: Record<string, unknown>;
  context: UnlockAadContext;
};
export function inspectUnlock(envelopeBytes: Uint8Array): UnlockInspection;
export function validateCryptoAdapter(
  cryptoAdapter: Record<string, unknown> | null | undefined,
): Record<string, unknown> | null;
export function createUnlockAdapter(options?: {
  capabilities?: { argon2id: boolean };
  cryptoAdapter?: Record<string, unknown> | null;
  now?: () => number;
}): Readonly<{
  unlockAsset(params: {
    envelopeBytes: Uint8Array;
    password: string;
    context?: UnlockAadContext | null;
    aad?: string;
    slotIndex?: number;
  }): Promise<{ plaintext: Uint8Array; observation: UnlockObservation }>;
  inspect(params: { envelopeBytes: Uint8Array }): Promise<UnlockInspection>;
}>;
