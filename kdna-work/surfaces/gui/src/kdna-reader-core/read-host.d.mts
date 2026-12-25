export const PUBLIC_READ_TUPLE: Readonly<Record<string, string>>;
export const PUBLIC_READ_POLICY: Readonly<{
  fileBytes: number;
  readBudgetBytes: number;
  controlBudgetBytes: number;
  permissionMs: number;
}>;
export function createPublicReadHost(options?: {
  policy?: Partial<Record<keyof typeof PUBLIC_READ_POLICY, number>>;
  now?: () => number;
  cryptoAdapter?: { sha256?: (bytes: Uint8Array) => Promise<Uint8Array | string> | Uint8Array | string } | null;
}): Readonly<{
  policy: Readonly<Record<string, number>>;
  checkAccess(options?: { signal?: AbortSignal }): { channel: string; code: string } | null;
  grantSelectedFile(
    bytes: Uint8Array,
    options?: { permission?: string; signal?: AbortSignal },
  ): Promise<
    | { status: "available"; data: { expiresAt: number; sha256: string; bytes: number } }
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
