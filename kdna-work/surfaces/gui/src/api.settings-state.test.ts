import { afterEach, expect, it, vi } from "vitest";
import { getAutomation, getBrowserRun, getSettings, getTrustedWorkspaces } from "./api";

afterEach(() => vi.unstubAllGlobals());

it.each([getSettings, getBrowserRun, getTrustedWorkspaces, () => getAutomation("synthetic")])(
  "rejects failed HTTP reads before an error body can become empty/default UI state", async read => {
    const json = vi.fn(async () => ({ detail: "synthetic unavailable" }));
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 503, json })));
    await expect(read()).rejects.toThrow();
    expect(json).not.toHaveBeenCalled();
  },
);

it("preserves the successful not-found automation response used to return to the list", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ error: "not found" }) })));
  await expect(getAutomation("removed")).resolves.toEqual({ error: "not found" });
});
