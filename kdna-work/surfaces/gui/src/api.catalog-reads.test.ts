import { afterEach, expect, it, vi } from "vitest";
import { getMcpServers, getPersonas, getProviders, getSessions, getSubscriptions } from "./api";
afterEach(() => vi.unstubAllGlobals());
const reads = [getMcpServers, getPersonas, getProviders, getSessions, getSubscriptions];
it.each(reads)("rejects HTTP errors without treating them as empty catalogues", async read => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 503, json: async () => ({ error: "unavailable" }) })));
  await expect(read()).rejects.toThrow();
});
it.each(reads)("rejects an error-shaped JSON body instead of passing it to a list renderer", async read => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ error: "unavailable" }) })));
  await expect(read()).rejects.toThrow();
});
it("rejects malformed provider rows but accepts a real empty provider array", async () => {
  const fetch = vi.fn().mockResolvedValueOnce({ ok: true, json: async () => [{ error: "not a provider" }] }).mockResolvedValue({ ok: true, json: async () => [] });
  vi.stubGlobal("fetch", fetch);
  await expect(getProviders()).rejects.toThrow();
  await expect(getProviders()).resolves.toEqual([]);
});
