import { describe, expect, it } from "vitest";
import type { RecentWorkspace } from "./api";
import { isTemporaryPath, usableSpaces } from "./recentSpaces";

const w = (path: string, exists = true): RecentWorkspace => ({
  path,
  name: path.split("/").filter(Boolean).pop() || path,
  exists,
});

describe("recent spaces — 最近使用 lists only folders a user can actually re-open", () => {
  it("keeps an existing, non-temp folder", () => {
    expect(usableSpaces([w("/Users/me/Projects/handbook")])).toHaveLength(1);
  });

  it("drops folders that no longer exist", () => {
    expect(usableSpaces([w("/Users/me/Gone", false)])).toEqual([]);
  });

  it("drops OS temp / scratch locations", () => {
    const temps = [
      "/tmp/kdna-ci-ws",
      "/private/tmp/kdna-ci-ws",
      "/var/folders/3n/gp1xrgcd7jsc0bgdx9rtz89c0000gn/T/kdna-a11y-ws",
      "/private/var/folders/3n/ab/T/scratch",
    ];
    expect(usableSpaces(temps.map((p) => w(p)))).toEqual([]);
    for (const p of temps) expect(isTemporaryPath(p)).toBe(true);
  });

  it("does not mistake a user folder for a temp root", () => {
    // "/tmp-junk" is not inside /tmp, and a folder merely NAMED tmp is still a real folder.
    expect(isTemporaryPath("/Users/me/tmp")).toBe(false);
    expect(isTemporaryPath("/Users/me/tmp-junk")).toBe(false);
    expect(isTemporaryPath("/Users/me/Projects/tmp")).toBe(false);
    expect(usableSpaces([w("/Users/me/Projects/tmp")])).toHaveLength(1);
  });

  it("treats an empty path as unusable", () => {
    expect(isTemporaryPath("")).toBe(true);
    expect(usableSpaces([w("")])).toEqual([]);
  });

  it("de-duplicates and preserves order", () => {
    const list = [w("/Users/me/A"), w("/Users/me/B"), w("/Users/me/A")];
    expect(usableSpaces(list).map((x) => x.path)).toEqual(["/Users/me/A", "/Users/me/B"]);
  });

  it("tolerates a null list (server not answering yet)", () => {
    expect(usableSpaces(null)).toEqual([]);
    expect(usableSpaces(undefined)).toEqual([]);
  });
});
