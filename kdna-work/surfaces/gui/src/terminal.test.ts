// 终端 bridge (step 18, D32). The emulator and the pty are proven elsewhere — the visual gate
// renders the real tab in a real browser, and `src-tauri/tests/terminal_pty.rs` runs a real shell.
// What has to hold HERE is the layer between them: which channel this window really has, that the
// injected seam is used the same way the Tauri path is, and that the byte stream survives intact.
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  decodeTerminalChunk,
  killTerminal,
  resizeTerminal,
  spawnTerminal,
  subscribeTerminal,
  terminalChannel,
  writeTerminal,
} from "./terminal";

const b64 = (bytes: Uint8Array): string => btoa(String.fromCharCode(...bytes));

afterEach(() => {
  delete (globalThis as any).__KDNAWORK_TERMINAL__;
  delete (globalThis as any).__TAURI__;
});

describe("the terminal this window really has", () => {
  it("says 'none' in a browser window — there is no local shell to promise", () => {
    expect(terminalChannel()).toBe("none");
  });

  it("says 'pty' only when the desktop shell is really present", () => {
    (globalThis as any).__TAURI__ = { core: { invoke: vi.fn() } };
    expect(terminalChannel()).toBe("pty");
  });

  it("says 'injected' when a harness supplied the seam, and never calls Tauri for it", async () => {
    const invoke = vi.fn();
    (globalThis as any).__TAURI__ = { core: { invoke } };
    const spawn = vi.fn(async () => ({ session_id: "T", shell: "/bin/sh", cwd: "/tmp" }));
    (globalThis as any).__KDNAWORK_TERMINAL__ = { spawn };
    expect(terminalChannel()).toBe("injected");
    expect(await spawnTerminal({ cols: 90, rows: 20, cwd: "/tmp" })).toEqual({
      session_id: "T",
      shell: "/bin/sh",
      cwd: "/tmp",
    });
    expect(spawn).toHaveBeenCalledWith({ cols: 90, rows: 20, cwd: "/tmp" });
    expect(invoke).not.toHaveBeenCalled();
  });

  it("a seam without spawn cannot start a shell, and says so by returning nothing", async () => {
    (globalThis as any).__KDNAWORK_TERMINAL__ = { write: vi.fn() };
    expect(await spawnTerminal({ cols: 80, rows: 24 })).toBeNull();
  });

  it("a browser window cannot start a shell either (no invoke to reach)", async () => {
    expect(await spawnTerminal({ cols: 80, rows: 24 })).toBeNull();
  });

  it("passes input, resize and kill straight through to the injected session", async () => {
    const seam = {
      write: vi.fn(async () => {}),
      resize: vi.fn(async () => {}),
      kill: vi.fn(async () => {}),
    };
    (globalThis as any).__KDNAWORK_TERMINAL__ = seam;
    await writeTerminal("T", "echo hi\n");
    await resizeTerminal("T", 120, 40);
    await killTerminal("T");
    expect(seam.write).toHaveBeenCalledWith("T", "echo hi\n");
    expect(seam.resize).toHaveBeenCalledWith("T", 120, 40);
    expect(seam.kill).toHaveBeenCalledWith("T");
  });

  it("subscribes to the injected output stream and unsubscribes on request", () => {
    const off = vi.fn();
    const onData = vi.fn();
    (globalThis as any).__KDNAWORK_TERMINAL__ = {
      subscribe: (handlers: { onData?: (chunk: unknown) => void }) => {
        handlers.onData?.({ session_id: "T", data: b64(new TextEncoder().encode("hi")) });
        return off;
      },
    };
    const unsubscribe = subscribeTerminal({ onData });
    expect(onData).toHaveBeenCalledWith({ session_id: "T", data: b64(new TextEncoder().encode("hi")) });
    unsubscribe();
    expect(off).toHaveBeenCalled();
  });

  it("decodes a chunk byte-for-byte, including a character split across two chunks", () => {
    const bytes = new TextEncoder().encode("你");
    const first = bytes.slice(0, 1);
    const second = bytes.slice(1);
    // Neither half is valid UTF-8 on its own — decoding here must NOT be lossy, or a prompt that
    // arrives in two reads would print a replacement character forever.
    expect(Array.from(decodeTerminalChunk(b64(first)))).toEqual(Array.from(first));
    const joined = new Uint8Array([
      ...decodeTerminalChunk(b64(first)),
      ...decodeTerminalChunk(b64(second)),
    ]);
    expect(new TextDecoder().decode(joined)).toBe("你");
  });
});
