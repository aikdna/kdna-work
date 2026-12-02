import { afterEach, expect, it, vi } from "vitest";
import { getConnectors, getDmRoute, getInboxRouting, getRecentChannels, getUnrouted } from "./api";

afterEach(() => vi.unstubAllGlobals());
const listReads = [
  { read: getConnectors, key: "connectors" },
  { read: getInboxRouting, key: "bindings" },
  { read: getRecentChannels, key: "channels" },
  { read: getUnrouted, key: "items" },
];
it.each([...listReads.map(entry => entry.read), getDmRoute])("rejects failed inbox reads before consuming error bodies", async read => {
  const json = vi.fn(async () => ({ error: "synthetic failure" }));
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 503, json })));
  await expect(read()).rejects.toThrow();
  expect(json).not.toHaveBeenCalled();
});
it.each(listReads)("rejects malformed $key instead of showing an empty or broken list", async ({ read, key }) => {
  for (const payload of [{ error: "synthetic failure" }, { [key]: {} }, { [key]: [null] }]) {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => payload })));
    await expect(read()).rejects.toThrow();
  }
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ [key]: [] }) })));
  await expect(read()).resolves.toEqual([]);
});
it("distinguishes an explicit empty DM route from missing or invalid data", async () => {
  for (const payload of [{}, { dm_session: false }, { dm_session: {} }]) {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => payload })));
    await expect(getDmRoute()).rejects.toThrow();
  }
  for (const dm_session of [null, "known-session"]) {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ dm_session }) })));
    await expect(getDmRoute()).resolves.toBe(dm_session);
  }
});
