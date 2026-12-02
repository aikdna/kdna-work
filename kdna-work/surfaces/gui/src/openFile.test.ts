// The Finder open-file bridge is mostly an inert-in-browser listener; the one piece
// worth pinning is the display-name derivation, because it feeds user-visible copy
// and must never mangle (or re-interpret) the path it is handed.
import { describe, expect, it } from "vitest";
import { fileNameOf, isKdnaFileName, listenPendingOpenKdna } from "./openFile";
import type { ClaimedKdnaFile } from "./tauri";

describe("fileNameOf", () => {
  it("returns the last component of a POSIX path", () => {
    expect(fileNameOf("/Users/someone/Desktop/team-rules.kdna")).toBe("team-rules.kdna");
  });

  it("tolerates Windows separators and trailing slashes", () => {
    expect(fileNameOf("C:\\Users\\someone\\a.kdna")).toBe("a.kdna");
    expect(fileNameOf("/tmp/dir/")).toBe("dir");
  });

  it("keeps a bare file name unchanged", () => {
    expect(fileNameOf("bare.kdna")).toBe("bare.kdna");
  });
});

describe("listenPendingOpenKdna", () => {
  it("is a no-op outside the Tauri shell and returns an unlisten function", () => {
    const calls: ClaimedKdnaFile[][] = [];
    const stop = listenPendingOpenKdna((files) => calls.push(files));
    expect(typeof stop).toBe("function");
    expect(() => stop()).not.toThrow();
    expect(calls).toEqual([]);
    expect(isKdnaFileName("asset.kdna")).toBe(true);
    expect(isKdnaFileName("notes.txt")).toBe(false);
  });
});
