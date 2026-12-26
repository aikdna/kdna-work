import type { UnlockAadContext, UnlockInspection, UnlockObservation, UnlockSlotInfo } from "./types";

export const PROFILE: string;
export const PROFILE_VERSION: string;
export const MAX_MEMBER_UNCOMPRESSED_BYTES: number;
export const MAX_ARCHIVE_UNCOMPRESSED_BYTES: number;
export const MAX_ENVELOPE_CBOR_BYTES: number;
export const MAX_COMPRESSION_RATIO: number;
export const RFC0018_ERROR_CODES: ReadonlySet<string>;

export class EnvelopeError extends Error {
  readonly code: string;
  readonly field?: string;
  constructor(code: string, message: string, field?: string);
}

export function bytesToBase64(bytes: Uint8Array): string;
export function decodedCanonicalBase64(
  value: unknown,
  field: string,
  length?: number,
  code?: string,
  ErrorClass?: typeof EnvelopeError,
): Uint8Array;
export function isContainerBytes(bytes: unknown): bytes is Uint8Array;
export function readContainerMembers(
  bytes: Uint8Array,
  ErrorClass?: typeof EnvelopeError,
): Map<string, Uint8Array>;
export function locateProtectedEntry(
  bytes: Uint8Array,
  ErrorClass?: typeof EnvelopeError,
): {
  envelopeBytes: Uint8Array;
  manifest: Record<string, unknown>;
  context: UnlockAadContext;
};
export function decodeEnvelopeCbor(
  bytes: Uint8Array,
  ErrorClass?: typeof EnvelopeError,
): Record<string, unknown>;
export function validateKdfParams(
  slot: Record<string, unknown>,
  ErrorClass?: typeof EnvelopeError,
): void;
export function validateEnvelope(
  envelope: Record<string, unknown>,
  options?: { slotIndex?: number },
  ErrorClass?: typeof EnvelopeError,
): { slot: Record<string, unknown>; selection: UnlockSlotInfo };
export function buildCanonicalAad(
  context: UnlockAadContext | Record<string, unknown> | null | undefined,
  explicitAad?: string,
  ErrorClass?: typeof EnvelopeError,
): { aadText: string; aadBytes: Uint8Array };
export function normalizeAdapterError(
  error: unknown,
  fallbackCode: string,
  ErrorClass?: typeof EnvelopeError,
): EnvelopeError;
export function buildUnlockObservation(params: {
  selection: UnlockSlotInfo;
  now?: () => number;
}): UnlockObservation;
export function inspectUnlock(
  envelopeBytes: Uint8Array,
  ErrorClass?: typeof EnvelopeError,
): UnlockInspection;
