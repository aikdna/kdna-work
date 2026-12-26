import type { UnlockInspection, UnlockObservation } from "./types";

export interface RegisteredUnlockFn {
  (params: {
    envelopeBytes: Uint8Array;
    password: string;
    context?: unknown;
    slotIndex?: number;
  }): Promise<{ plaintext?: Uint8Array; plaintextEntryBytes?: Uint8Array; observation?: UnlockObservation | null }>;
  inspect?: (params: { envelopeBytes: Uint8Array }) => Promise<UnlockInspection>;
}

export function isProtectionRefusal(code?: string | null): boolean;
export function registerUnlock(fn: RegisteredUnlockFn): void;
export function unlockAvailable(): boolean;
export function unlockMessage(code?: string | null): string;
export function protectedReadMessage(code?: string | null): string;
export function inspectAsset(params?: { assetBytes?: Uint8Array }): Promise<UnlockInspection | null>;
export function isProtectedContainer(params?: { assetBytes?: Uint8Array }): Promise<boolean>;
export function isNonTypableDeviceSlot(
  slotEntry: string | { slot?: string; kdf_profile?: string; kdf?: string } | null | undefined,
): boolean;
export function selectDefaultUnlockSlotIndex(
  slots: Array<{ slot?: string; kdf_profile?: string; kdf?: string }> | null | undefined,
): number;
export function unlockAsset(params?: {
  assetBytes?: Uint8Array;
  password?: string;
  context?: unknown;
  slotIndex?: number;
}): Promise<
  | { status: "available"; plaintextEntryBytes: Uint8Array; observation: UnlockObservation | null }
  | { status: "unavailable" | "failed"; code: string }
>;
