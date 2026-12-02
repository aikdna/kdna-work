import { afterEach, describe, expect, it, vi } from "vitest";
import { readFile, readFileResult } from "./attach";

afterEach(() => vi.unstubAllGlobals());

describe("local attachment preflight", () => {
  it("reports unsupported and oversized files instead of losing them", async () => {
    expect(await readFileResult(new File(["x"], "archive.zip"))).toEqual({ ok: false, reason: "unsupported" });
    const large = new File(["x"], "large.txt");
    Object.defineProperty(large, "size", { value: 10 * 1024 * 1024 + 1 });
    expect(await readFileResult(large)).toEqual({ ok: false, reason: "oversize" });
  });

  it("reports reader errors, aborts and synchronous exceptions", async () => {
    for (const failure of ["error", "abort", "throw"]) {
      vi.stubGlobal("FileReader", class {
        onerror?: () => void;
        onabort?: () => void;
        readAsText() {
          if (failure === "throw") throw new Error("unreadable");
          if (failure === "error") this.onerror?.();
          else this.onabort?.();
        }
      });
      expect(await readFileResult(new File(["x"], "data.txt"))).toEqual({ ok: false, reason: "readerror" });
    }
  });

  it("rejects text over the WS limit and counts Unicode code points like the server", async () => {
    expect(await readFileResult(new File(["a".repeat(200001)], "long.txt"))).toEqual({ ok: false, reason: "text_limit" });
    expect((await readFileResult(new File(["😀".repeat(200000)], "emoji.txt"))).ok).toBe(true);
  });

  it("retains the legacy nullable reader contract", async () => {
    expect(await readFile(new File(["abc"], "data.txt", { type: "text/plain" })))
      .toEqual({ kind: "text", name: "data.txt", mime: "text/plain", text: "abc" });
    expect(await readFile(new File(["x"], "archive.zip"))).toBeNull();
  });
});
