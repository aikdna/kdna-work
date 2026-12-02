import type {
  UnlockAadContext,
  UnlockInspection,
  UnlockObservation,
} from "./types";

export function isContainerBytes(bytes: unknown): bytes is Uint8Array;
export function readContainerMembers(bytes: Uint8Array): Map<string, Uint8Array>;
export function locateProtectedEntry(bytes: Uint8Array): {
  envelopeBytes: Uint8Array;
  manifest: Record<string, unknown>;
  context: UnlockAadContext;
};
export function inspectUnlock(envelopeBytes: Uint8Array): UnlockInspection;
export function createUnlockAdapter(options?: {
  capabilities?: { argon2id: boolean };
}): Readonly<{
  unlockAsset(params: {
    envelopeBytes: Uint8Array;
    password: string;
    context?: UnlockAadContext | null;
    slotIndex?: number;
  }): Promise<{ plaintext: Uint8Array; observation: UnlockObservation }>;
  inspect(params: { envelopeBytes: Uint8Array }): Promise<UnlockInspection>;
}>;
