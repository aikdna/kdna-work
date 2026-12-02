// The 终端 tab's bridge to the desktop shell (step 18, D32).
//
// Owner decision 2026-09-18 (option **A** of the boundary paper): the terminal is a REAL local
// shell. Whatever is typed into it runs on this machine as this app's process user — no sandbox,
// no command allow-list, no model approval. This file's first job is therefore not convenience
// but honesty: the UI must never have to guess whether THIS window has a terminal.
//
//   · "pty"      — the desktop shell is present (`__TAURI__`), so `terminal_spawn` starts a real
//                  pty over `portable-pty`. A browser window never has this.
//   · "injected" — a harness supplied `__KDNAWORK_TERMINAL__`. Same narrow-seam convention as
//                  `__KDNAWORK_UPDATER__` (step 16): production never sets it; the visual gate
//                  uses it to measure the tab's rendering and input wiring in a plain browser,
//                  where there is no pty to talk to. The REAL path is proven by the Rust test
//                  (`src-tauri/tests/terminal_pty.rs`), not by this seam.
//   · "none"     — a browser window. There is no local shell to run, so the tab says exactly
//                  that instead of drawing a console that cannot run anything.
//
// Output travels as base64 because it is a byte stream: an escape sequence, or a UTF-8 character
// split across two pty reads, must survive the trip. `decodeTerminalChunk` is the one decoder, so
// the real path and the injected seam cannot drift apart.

import { isTauri } from "./tauri";

// What `terminal_spawn` reports: the session handle plus the shell and cwd it REALLY started
// with. The status line states these two facts, so they are never invented in the UI.
export type TerminalSpawnResult = {
  session_id: string;
  shell: string;
  cwd: string;
  pid?: number | null;
};

// One chunk of pty output (`data` is base64 — see the note above).
export type TerminalChunk = { session_id: string; data: string };

// The shell exited: its own `exit`, or a kill. `exit_code` is null when it could not be read.
export type TerminalExit = { session_id: string; exit_code: number | null };

export type TerminalChannel = "pty" | "injected" | "none";

// The narrow object a gate harness may inject to measure the tab in a browser. Deliberately the
// same shape as the real path (spawn / write / resize / kill + a subscription for output), so the
// component under test is the production component, not a mock of it.
type InjectedTerminal = {
  spawn?: (
    opts: { cols: number; rows: number; cwd?: string },
  ) => TerminalSpawnResult | Promise<TerminalSpawnResult>;
  write?: (sessionId: string, data: string) => void | Promise<void>;
  resize?: (sessionId: string, cols: number, rows: number) => void | Promise<void>;
  kill?: (sessionId: string) => void | Promise<void>;
  subscribe?: (handlers: {
    onData?: (chunk: TerminalChunk) => void;
    onExit?: (exit: TerminalExit) => void;
  }) => void | (() => void);
};

const injectedTerminal = (): InjectedTerminal | null =>
  ((globalThis as any).__KDNAWORK_TERMINAL__ as InjectedTerminal | undefined) ?? null;

// Does THIS window have a terminal, and if so which kind? Asked before anything is promised.
export function terminalChannel(): TerminalChannel {
  if (injectedTerminal()) return "injected";
  return isTauri() ? "pty" : "none";
}

const invoke = async <T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> => {
  const tauri = (globalThis as any).__TAURI__;
  if (!tauri?.core?.invoke) return null;
  try {
    return (await tauri.core.invoke(cmd, args)) as T;
  } catch {
    return null;
  }
};

const listen = (event: string, handler: (payload: any) => void): (() => void) | undefined => {
  const l = (globalThis as any).__TAURI__?.event?.listen;
  if (!l) return undefined;
  let unlisten: (() => void) | undefined;
  l(event, (e: { payload: any }) => handler(e.payload))
    .then((u: () => void) => {
      unlisten = u;
    })
    .catch(() => {});
  return () => unlisten?.();
};

// Start a shell. `cwd` is the current space root; Rust falls back to `$HOME` when it is not a
// directory, so a stale space can never turn into a failed spawn. `null` means it did not start —
// the caller shows the failure rather than an empty console.
export async function spawnTerminal(opts: {
  cols: number;
  rows: number;
  cwd?: string;
}): Promise<TerminalSpawnResult | null> {
  const injected = injectedTerminal();
  if (injected) {
    if (!injected.spawn) return null;
    try {
      return await injected.spawn(opts);
    } catch {
      return null;
    }
  }
  const args: Record<string, unknown> = { cols: opts.cols, rows: opts.rows };
  if (opts.cwd) args.cwd = opts.cwd;
  return invoke<TerminalSpawnResult>("terminal_spawn", args);
}

// Bytes the user typed. They go to the shell unexamined — it is already their own authority.
export async function writeTerminal(sessionId: string, data: string): Promise<void> {
  const injected = injectedTerminal();
  if (injected) {
    await injected.write?.(sessionId, data);
    return;
  }
  await invoke<null>("terminal_write", { session_id: sessionId, data });
}

// Tell the pty its window changed size (so prompts and full-screen programs reflow).
export async function resizeTerminal(sessionId: string, cols: number, rows: number): Promise<void> {
  const injected = injectedTerminal();
  if (injected) {
    await injected.resize?.(sessionId, cols, rows);
    return;
  }
  await invoke<null>("terminal_resize", { session_id: sessionId, cols, rows });
}

// End the session (the shell and the jobs it started).
export async function killTerminal(sessionId: string): Promise<void> {
  const injected = injectedTerminal();
  if (injected) {
    await injected.kill?.(sessionId);
    return;
  }
  await invoke<null>("terminal_kill", { session_id: sessionId });
}

// Subscribe to pty output and exits. Returns an unsubscribe function.
export function subscribeTerminal(handlers: {
  onData?: (chunk: TerminalChunk) => void;
  onExit?: (exit: TerminalExit) => void;
}): () => void {
  const injected = injectedTerminal();
  if (injected?.subscribe) {
    const off = injected.subscribe(handlers);
    return () => {
      if (typeof off === "function") off();
    };
  }
  const cleanups: Array<(() => void) | undefined> = [
    listen("terminal:data", (payload) => handlers.onData?.(payload as TerminalChunk)),
    listen("terminal:exit", (payload) => handlers.onExit?.(payload as TerminalExit)),
  ];
  return () => cleanups.forEach((c) => c?.());
}

// base64 → the exact bytes the pty produced. Nothing is decoded as text here: xterm's own UTF-8
// decoder is the one that handles a character split across two chunks correctly, and it can only
// do that if it is handed the bytes.
export function decodeTerminalChunk(data: string): Uint8Array {
  const binary = atob(data);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return bytes;
}
