export const PROTECTED_READ_TUPLE: Readonly<Record<string, string>>;
export const PROTECTED_READ_TUPLE_06: Readonly<Record<string, string>>;
export function createProtectedReadHost(options?: {
  sdk?: Record<string, unknown> | null;
  policy?: Record<string, number>;
  now?: () => number;
  cryptoAdapter?: { sha256?: (bytes: Uint8Array) => Promise<Uint8Array | string> | Uint8Array | string } | null;
}): Readonly<{
  policy: Readonly<Record<string, number>>;
  checkAccess(options?: { signal?: AbortSignal }): { channel: string; code: string } | null;
  grantUnlockedFile(
    bytes: Uint8Array,
    material: { plaintextEntryBytes: Uint8Array; observation: Record<string, unknown> },
    options?: { permission?: string; signal?: AbortSignal },
  ): Promise<
    | {
        status: "available";
        data: { expiresAt: number; sha256: string; bytes: number; disclosure: unknown };
      }
    | { status: "denied" | "failed"; code?: string }
  >;
  read(
    mode: string,
    options?: {
      judgmentId?: string;
      judgmentIds?: string[] | null;
      handle?: Record<string, unknown> | null;
      signal?: AbortSignal;
      budgetBytes?: number;
    },
  ): Promise<Record<string, unknown>>;
  originalBytes(): Uint8Array | null;
  close(): void;
}>;
