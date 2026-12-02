import type { ReaderSource } from "./types";

export function startPublicReadWorker(
  urlOrWorker: string | URL | Worker | (() => Worker),
): Promise<ReaderSource<{ name?: string; bytes?: Uint8Array }>>;
