// W1 R2 — provider REST helpers must judge HTTP status AND body truthfully. A non-2xx
// response (even one whose body carries ok:true), a missing/non-boolean `ok`, a non-JSON
// body, or an explicit error are all failures; only a genuine 2xx + ok:true succeeds.
import { afterEach, describe, expect, it, vi } from "vitest";
import { setProvider, verifyProvider, removeProvider } from "./api";

afterEach(() => vi.unstubAllGlobals());

const okJson = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

describe("provider REST strict result parsing", () => {
  it.each([setProvider, verifyProvider])("HTTP 500 carrying ok:true is a failure (%#)", async (fn) => {
    vi.stubGlobal("fetch", vi.fn(async () => okJson(500, { ok: true })));
    const result = await fn("openai", { api_key: "synthetic-test" }).catch(() => ({ ok: false }));
    expect(result.ok).toBe(false);
  });

  it.each([setProvider, verifyProvider])("HTTP 200 with ok:false is a failure (%#)", async (fn) => {
    vi.stubGlobal("fetch", vi.fn(async () => okJson(200, { ok: false, error: "rejected" })));
    const result = await fn("openai", { api_key: "synthetic-test" }).catch(() => ({ ok: false }));
    expect(result.ok).toBe(false);
  });

  it.each([setProvider, verifyProvider])("HTTP 200 with missing ok is a failure (%#)", async (fn) => {
    vi.stubGlobal("fetch", vi.fn(async () => okJson(200, { provider: "openai" })));
    const result = await fn("openai", { api_key: "synthetic-test" }).catch(() => ({ ok: false }));
    expect(result.ok).toBe(false);
  });

  it.each([setProvider, verifyProvider])("HTTP 200 with non-boolean ok is a failure (%#)", async (fn) => {
    vi.stubGlobal("fetch", vi.fn(async () => okJson(200, { ok: "true" })));
    const result = await fn("openai", { api_key: "synthetic-test" }).catch(() => ({ ok: false }));
    expect(result.ok).toBe(false);
  });

  it.each([setProvider, verifyProvider])("non-JSON HTTP 200 body is a failure (%#)", async (fn) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>error</html>", { status: 200 })));
    const result = await fn("openai", { api_key: "synthetic-test" }).catch(() => ({ ok: false }));
    expect(result.ok).toBe(false);
  });

  it.each([setProvider, verifyProvider])("genuine 2xx + ok:true succeeds (%#)", async (fn) => {
    vi.stubGlobal("fetch", vi.fn(async () => okJson(200, { ok: true })));
    const result = await fn("openai", { api_key: "synthetic-test" }).catch(() => ({ ok: false }));
    expect(result.ok).toBe(true);
  });

  it.each([setProvider, verifyProvider])(
    "HTTP 200 with ok:true plus an explicit error is a failure (%#)",
    async (fn) => {
      vi.stubGlobal("fetch", vi.fn(async () => okJson(200, { ok: true, error: "synthetic operation failed" })));
      const result = await fn("openai", { api_key: "synthetic-test" }).catch(() => ({ ok: false }));
      expect(result.ok).toBe(false);
    },
  );

  it("HTTP 200 with ok:true plus an explicit error is a failure for removeProvider", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => okJson(200, { ok: true, error: "synthetic operation failed" })));
    const result = await removeProvider("openai").catch(() => ({ ok: false }));
    expect(result.ok).toBe(false);
  });

  it.each([setProvider, verifyProvider])("HTTP 200 with ok:true and error null succeeds (%#)", async (fn) => {
    vi.stubGlobal("fetch", vi.fn(async () => okJson(200, { ok: true, error: null })));
    const result = await fn("openai", { api_key: "synthetic-test" }).catch(() => ({ ok: false }));
    expect(result.ok).toBe(true);
  });
});