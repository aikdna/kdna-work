import type { ReadSession, ReaderSource } from "./types";

export function createReadSession<TOpenInput = unknown>(
  source: ReaderSource<TOpenInput>,
): ReadSession<TOpenInput>;
