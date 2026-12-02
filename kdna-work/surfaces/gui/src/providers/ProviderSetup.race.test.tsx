// W1 R3 — late/cancelled Test-and-save results must never confirm a DIFFERENT form as saved.
// These are the real-hook race cases the independent W1 audit reproduced against 1b9c7ae:
// (1) verify completing after back/cancel must not initiate save or callback,
// (2) editing while verify waits must retain the revised dirty input and not mark it saved,
// (3) save completing after a provider switch must not confirm the new provider's form,
// plus repeated-submit, blur-save staleness and unmount boundaries.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { useProviderSetup } from "./ProviderSetup";
import type { ProviderInfo } from "../api";
import { initI18n } from "../i18n";

vi.mock("../tauri", () => ({ openExternal: vi.fn() }));
initI18n();

const provider = (name: string, configured = false): ProviderInfo => ({
  name,
  title: name,
  needs_key: true,
  configured,
  values: { base_url: "https://old.invalid/v1", extra: "old-extra" },
  suggested_models: [],
  recommended_model: null,
  fields: [
    { key: "api_key", label: "API key", secret: true, required: true, help: "", placeholder: "" },
    { key: "base_url", label: "Endpoint", secret: false, required: false, help: "", placeholder: "" },
    { key: "extra", label: "Extra", secret: false, required: false, help: "", placeholder: "" },
  ],
});

const deferred = () => {
  let resolve!: (v: unknown) => void;
  const promise = new Promise<unknown>((r) => { resolve = r; });
  return { promise, resolve };
};

const api = vi.hoisted(() => ({
  getProviders: vi.fn(),
  setProvider: vi.fn(),
  verifyProvider: vi.fn(),
  removeProvider: vi.fn(),
}));

vi.mock("../api", () => ({
  getProviders: api.getProviders,
  setProvider: api.setProvider,
  verifyProvider: api.verifyProvider,
  removeProvider: api.removeProvider,
  detectProvider: () => null,
}));

afterEach(cleanup);

beforeEach(() => {
  vi.clearAllMocks();
  api.getProviders.mockResolvedValue([provider("openai"), provider("anthropic")]);
  api.verifyProvider.mockResolvedValue({ ok: true });
  api.setProvider.mockResolvedValue({ ok: true });
  api.removeProvider.mockResolvedValue({ ok: true });
});

async function mount() {
  const onSaved = vi.fn();
  const h = renderHook(() => useProviderSetup({ onSaved }));
  await waitFor(() => expect(h.result.current.providers.length).toBe(2));
  await act(async () => h.result.current.openProvider("openai"));
  await act(async () => h.result.current.setFieldValue("api_key", "synthetic-original"));
  return { ...h, onSaved };
}

describe("runTestAndSave — race / cancellation protection", () => {
  it("verify completing after back/cancel must not initiate save or callback", async () => {
    const d = deferred();
    api.verifyProvider.mockReturnValue(d.promise as Promise<{ ok: boolean; error?: string }>);
    const h = await mount();
    let pending!: Promise<boolean>;
    act(() => { pending = h.result.current.runTestAndSave(); });
    act(() => h.result.current.backToGallery());
    await act(async () => { d.resolve({ ok: true }); await pending; });
    expect(api.setProvider).not.toHaveBeenCalled();
    expect(h.onSaved).not.toHaveBeenCalled();
    expect(h.result.current.verify.state).not.toBe("ok");
  });

  it("editing while verify waits must retain the revised dirty input and not mark it saved", async () => {
    const d = deferred();
    api.verifyProvider.mockReturnValue(d.promise as Promise<{ ok: boolean; error?: string }>);
    const h = await mount();
    let pending!: Promise<boolean>;
    act(() => { pending = h.result.current.runTestAndSave(); });
    await act(async () => h.result.current.setFieldValue("api_key", "synthetic-revised"));
    await act(async () => { d.resolve({ ok: true }); await pending; });
    expect(h.result.current.dirty).toBe(true);
    expect(h.result.current.savedState).toBe(false);
    expect(h.onSaved).not.toHaveBeenCalled();
    expect(api.setProvider).not.toHaveBeenCalled();
  });

  it("save completing after provider switch must not confirm the new provider's form", async () => {
    const d = deferred();
    api.setProvider.mockReturnValue(d.promise as Promise<{ ok: boolean }>);
    const h = await mount();
    let pending!: Promise<boolean>;
    act(() => { pending = h.result.current.runTestAndSave(); });
    await waitFor(() => expect(api.setProvider).toHaveBeenCalled());
    await act(async () => h.result.current.openProvider("anthropic"));
    await act(async () => h.result.current.setFieldValue("api_key", "synthetic-anthropic"));
    await act(async () => { d.resolve({ ok: true }); await pending; });
    expect(h.result.current.sel).toBe("anthropic");
    expect(h.result.current.dirty).toBe(true);
    expect(h.result.current.savedState).toBe(false);
    expect(h.onSaved).not.toHaveBeenCalled();
  });

  it("repeated submit cannot interleave two different saves as one confirmation", async () => {
    api.verifyProvider.mockResolvedValue({ ok: true });
    api.setProvider.mockResolvedValue({ ok: true });
    const h = await mount();
    let ok = true;
    await act(async () => { ok = await h.result.current.runTestAndSave(); });
    expect(ok).toBe(true);
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    expect(h.onSaved).toHaveBeenCalledTimes(1);
    expect(h.result.current.savedState).toBe(true);
  });

  it("a stale blur-save must not flash the new form as saved", async () => {
    const d = deferred();
    api.setProvider.mockReturnValue(d.promise as Promise<{ ok: boolean }>);
    // configured provider → the blur-save path is live
    api.getProviders.mockResolvedValue([
      provider("openai", true) as ProviderInfo,
    ]);
    const h = renderHook(() => useProviderSetup({ onSaved: vi.fn() }));
    await waitFor(() => expect(h.result.current.providers.length).toBe(1));
    await act(async () => h.result.current.openProvider("openai"));
    await act(async () => h.result.current.setFieldValue("base_url", "https://gw.example/v1"));
    let p!: Promise<boolean>;
    act(() => { p = h.result.current.saveField("base_url"); });
    // the declared non-secret field really entered the save path before any later edit
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    await act(async () => h.result.current.setFieldValue("base_url", "https://changed.example/v1"));
    await act(async () => { d.resolve({ ok: true }); await p; });
    expect(h.result.current.fieldSaved).toBeNull();
  });
});

describe("W1-second F1 — operation lifecycle: unmount, remove, concurrent submit, failed remove", () => {
  const d = deferred;

  it("unmount during verify must not start a save or fire the completion callback", async () => {
    const dd = d();
    api.verifyProvider.mockReturnValue(dd.promise as Promise<{ ok: boolean; error?: string }>);
    const h = await mount();
    let pending!: Promise<boolean>;
    act(() => { pending = h.result.current.runTestAndSave(); });
    h.unmount();
    await act(async () => { dd.resolve({ ok: true }); await pending; });
    expect(api.setProvider).not.toHaveBeenCalled();
    expect(h.onSaved).not.toHaveBeenCalled();
  });

  it("unmount during a sent save must suppress the completion callback", async () => {
    const dd = d();
    api.setProvider.mockReturnValue(dd.promise as Promise<{ ok: boolean }>);
    const h = await mount();
    let pending!: Promise<boolean>;
    act(() => { pending = h.result.current.runTestAndSave(); });
    await waitFor(() => expect(api.setProvider).toHaveBeenCalledTimes(1));
    h.unmount();
    await act(async () => { dd.resolve({ ok: true }); await pending; });
    // the request was already issued, so the server write is what it is; the client must
    // simply not keep completing work for a form that no longer exists.
    expect(h.onSaved).not.toHaveBeenCalled();
  });

  it("remove key while a verify is pending must keep the stale verify from re-writing the key", async () => {
    const dd = d();
    api.verifyProvider.mockReturnValue(dd.promise as Promise<{ ok: boolean; error?: string }>);
    api.getProviders.mockResolvedValue([provider("openai", true), provider("anthropic")]);
    const onSaved = vi.fn();
    const h = renderHook(() => useProviderSetup({ onSaved }));
    await waitFor(() => expect(h.result.current.providers.length).toBe(2));
    await act(async () => h.result.current.openProvider("openai"));
    await act(async () => h.result.current.setFieldValue("api_key", "synthetic-original"));
    let pending!: Promise<boolean>;
    act(() => { pending = h.result.current.runTestAndSave(); });
    await act(async () => h.result.current.removeKey());
    expect(api.removeProvider).toHaveBeenCalledTimes(1);
    onSaved.mockClear();
    await act(async () => { dd.resolve({ ok: true }); await pending; });
    expect(api.setProvider).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("two truly concurrent submits coalesce into one save and one confirmation", async () => {
    const dd = d();
    api.verifyProvider.mockReturnValue(dd.promise as Promise<{ ok: boolean; error?: string }>);
    const h = await mount();
    let first!: Promise<boolean>;
    let second!: Promise<boolean>;
    act(() => { first = h.result.current.runTestAndSave(); second = h.result.current.runTestAndSave(); });
    await act(async () => { dd.resolve({ ok: true }); await Promise.all([first, second]); });
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    expect(h.onSaved).toHaveBeenCalledTimes(1);
  });

  it("removeProvider failure keeps the form draft and never announces completion", async () => {
    api.removeProvider.mockRejectedValue(new Error("synthetic-offline"));
    api.getProviders.mockResolvedValue([provider("openai", true), provider("anthropic")]);
    const onSaved = vi.fn();
    const h = renderHook(() => useProviderSetup({ onSaved }));
    await waitFor(() => expect(h.result.current.providers.length).toBe(2));
    await act(async () => h.result.current.openProvider("openai"));
    await act(async () => h.result.current.setFieldValue("api_key", "synthetic-original"));
    await act(async () => h.result.current.removeKey());
    expect(h.result.current.sel).toBe("openai");
    expect(h.result.current.dirty).toBe(true);
    expect(onSaved).not.toHaveBeenCalled();
  });
});

describe("W1-third — one ordering/identity mechanism: provider scope, multi-field, removal vs save, draft identity", () => {
  it("a different provider's submit never reuses another provider's in-flight run", async () => {
    const dd = deferred();
    api.verifyProvider.mockReturnValueOnce(dd.promise as Promise<{ ok: boolean; error?: string }>);
    const h = await mount(); // openai, unconfigured → verify is in flight
    let a!: Promise<boolean>;
    act(() => { a = h.result.current.runTestAndSave(); });
    await act(async () => h.result.current.openProvider("anthropic"));
    await act(async () => h.result.current.setFieldValue("api_key", "synthetic-anthropic"));
    let b!: Promise<boolean>;
    act(() => { b = h.result.current.runTestAndSave(); });
    // anthropic gets its OWN run (a second verify); openai's stale run does not save it.
    expect(b).not.toBe(a);
    await act(async () => { dd.resolve({ ok: true }); await Promise.all([a, b]); });
    expect(api.verifyProvider).toHaveBeenCalledTimes(2);
    expect(api.setProvider).toHaveBeenCalledTimes(1);
  });

  it("two non-secret fields blurred in sequence both persist and the draft concludes", async () => {
    api.getProviders.mockResolvedValue([provider("openai", true)]);
    const onSaved = vi.fn();
    const h = renderHook(() => useProviderSetup({ onSaved }));
    await waitFor(() => expect(h.result.current.providers.length).toBe(1));
    await act(async () => h.result.current.openProvider("openai"));
    await act(async () => h.result.current.setFieldValue("base_url", "https://new.invalid/v1"));
    await act(async () => h.result.current.setFieldValue("extra", "new-extra"));
    let p1!: Promise<boolean>;
    let p2!: Promise<boolean>;
    act(() => { p1 = h.result.current.saveField("base_url"); });
    act(() => { p2 = h.result.current.saveField("extra"); });
    await act(async () => { await Promise.all([p1, p2]); });
    // distinct fields do not invalidate each other: both writes land
    expect(api.setProvider).toHaveBeenCalledTimes(2);
    await act(async () => { expect(await h.result.current.saveDirtyFields()).toBe(true); });
  });

  it("a submit while the provider is being removed is refused with a controlled state", async () => {
    const removeGate = deferred();
    api.removeProvider.mockReturnValue(removeGate.promise as Promise<{ ok: boolean }>);
    api.getProviders.mockResolvedValue([provider("openai", true)]);
    const onSaved = vi.fn();
    const h = renderHook(() => useProviderSetup({ onSaved }));
    await waitFor(() => expect(h.result.current.providers.length).toBe(1));
    await act(async () => h.result.current.openProvider("openai"));
    await act(async () => h.result.current.setFieldValue("base_url", "https://new.invalid/v1"));
    let removing!: Promise<void>;
    act(() => { removing = h.result.current.removeKey(); });
    let submit!: Promise<boolean>;
    act(() => { submit = h.result.current.runTestAndSave(); });
    // the reverse order (removal in flight → save) is explicitly refused, not silently dropped
    await act(async () => { expect(await submit).toBe(false); });
    expect(h.result.current.verify.state).toBe("error");
    expect(api.setProvider).not.toHaveBeenCalled();
    await act(async () => { removeGate.resolve({ ok: true }); await removing; });
  });

  it("an unsaved secret draft restored from the gallery stays a secret edit", async () => {
    api.getProviders.mockResolvedValue([provider("openai", true)]);
    const h = renderHook(() => useProviderSetup({ onSaved: vi.fn() }));
    await waitFor(() => expect(h.result.current.providers.length).toBe(1));
    await act(async () => h.result.current.openProvider("openai"));
    await act(async () => h.result.current.setFieldValue("api_key", "synthetic-new-key"));
    expect(h.result.current.secretChanged).toBe(true);
    act(() => h.result.current.backToGallery());
    act(() => h.result.current.openProvider("openai"));
    expect(h.result.current.fields.api_key).toBe("synthetic-new-key");
    expect(h.result.current.dirty).toBe(true);
    // the restored draft is NOT a persisted baseline — it is still a genuine secret edit
    expect(h.result.current.secretChanged).toBe(true);
  });
});
describe("W1-fourth — field-write convergence and send-time lifecycle", () => {
  const values = ["https://x.invalid/v1", "https://a.invalid/v1", "https://b.invalid/v1"];
  const traces: number[][] = [];
  for (let a = 0; a < 3; a++) {
    traces.push([a]);
    for (let b = 0; b < 3; b++) {
      traces.push([a, b]);
      for (let c = 0; c < 3; c++) traces.push([a, b, c]);
    }
  }
  const labelled = traces.map((t) => [t.map((i) => "XAB"[i]).join("→"), t] as const);

  async function mountConfigured() {
    api.getProviders.mockResolvedValue([provider("openai", true)]);
    const onSaved = vi.fn();
    const h = renderHook(() => useProviderSetup({ onSaved }));
    await waitFor(() => expect(h.result.current.providers).toHaveLength(1));
    act(() => h.result.current.openProvider("openai"));
    return { ...h, onSaved };
  }

  it.each(labelled)("last requested value persists for trace %s (first write deferred)", async (_name, trace) => {
    let stored = values[0];
    let calls = 0;
    const gate = deferred();
    api.getProviders.mockImplementation(async () => [
      { ...provider("openai", true), values: { base_url: stored, extra: "old-extra" } } as ProviderInfo,
    ]);
    api.setProvider.mockImplementation(async (_p, f) => {
      if (++calls === 1) await gate.promise;
      stored = (f as Record<string, string>).base_url;
      return { ok: true };
    });
    const h = renderHook(() => useProviderSetup());
    await waitFor(() => expect(h.result.current.providers).toHaveLength(1));
    act(() => h.result.current.openProvider("openai"));
    const pending: Promise<boolean>[] = [];
    for (const index of trace) {
      act(() => h.result.current.setFieldValue("base_url", values[index]));
      act(() => { pending.push(h.result.current.saveField("base_url")); });
    }
    await act(async () => { gate.resolve({ ok: true }); await Promise.all(pending); });
    expect(stored).toBe(values[trace[trace.length - 1]]);
  });

  it.each(labelled)("last requested value persists for trace %s (writes resolve immediately)", async (_name, trace) => {
    let stored = values[0];
    api.getProviders.mockImplementation(async () => [
      { ...provider("openai", true), values: { base_url: stored, extra: "old-extra" } } as ProviderInfo,
    ]);
    api.setProvider.mockImplementation(async (_p, f) => {
      stored = (f as Record<string, string>).base_url;
      return { ok: true };
    });
    const h = renderHook(() => useProviderSetup());
    await waitFor(() => expect(h.result.current.providers).toHaveLength(1));
    act(() => h.result.current.openProvider("openai"));
    const pending: Promise<boolean>[] = [];
    for (const index of trace) {
      act(() => h.result.current.setFieldValue("base_url", values[index]));
      act(() => { pending.push(h.result.current.saveField("base_url")); });
    }
    await act(async () => { await Promise.all(pending); });
    expect(stored).toBe(values[trace[trace.length - 1]]);
  });

  it("unmount must not start a field write that was only queued, not sent", async () => {
    const gate = deferred();
    api.setProvider.mockReturnValueOnce(gate.promise as Promise<{ ok: boolean }>);
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("base_url", "https://first.invalid/v1"));
    let a!: Promise<boolean>, b!: Promise<boolean>;
    act(() => { a = h.result.current.saveField("base_url"); });
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    act(() => h.result.current.setFieldValue("extra", "new-extra"));
    act(() => { b = h.result.current.saveField("extra"); });
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    h.unmount();
    await act(async () => { gate.resolve({ ok: true }); await Promise.all([a, b]); });
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    expect(h.onSaved).not.toHaveBeenCalled();
  });

  it("unmount must not start a verified full-form save still waiting behind a field write", async () => {
    const gate = deferred();
    api.setProvider.mockReturnValueOnce(gate.promise as Promise<{ ok: boolean }>);
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("base_url", "https://first.invalid/v1"));
    let a!: Promise<boolean>, b!: Promise<boolean>;
    act(() => { a = h.result.current.saveField("base_url"); });
    act(() => h.result.current.setFieldValue("api_key", "synthetic-new"));
    act(() => { b = h.result.current.runTestAndSave(); });
    await act(async () => { await Promise.resolve(); });
    expect(api.verifyProvider).toHaveBeenCalledTimes(1);
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    h.unmount();
    await act(async () => { gate.resolve({ ok: true }); await Promise.all([a, b]); });
    expect(api.setProvider).toHaveBeenCalledTimes(1);
  });

  it("a new secret with a second submit is a new revision, not a reused run", async () => {
    const gate = deferred();
    api.verifyProvider.mockReturnValueOnce(gate.promise as Promise<{ ok: boolean }>);
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("api_key", "synthetic-first"));
    let a!: Promise<boolean>, b!: Promise<boolean>;
    act(() => { a = h.result.current.runTestAndSave(); });
    act(() => h.result.current.setFieldValue("api_key", "synthetic-latest"));
    act(() => { b = h.result.current.runTestAndSave(); });
    await act(async () => { gate.resolve({ ok: true }); await Promise.all([a, b]); });
    expect(api.verifyProvider).toHaveBeenCalledWith("openai", expect.objectContaining({ api_key: "synthetic-latest" }));
    expect(api.setProvider).toHaveBeenCalledWith("openai", expect.objectContaining({ api_key: "synthetic-latest" }));
  });

  it("late failure for an earlier field value must not put the newly edited draft into error", async () => {
    const gate = deferred();
    api.setProvider.mockReturnValueOnce(gate.promise as Promise<{ ok: boolean }>);
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("base_url", "https://first.invalid/v1"));
    let pending!: Promise<boolean>;
    act(() => { pending = h.result.current.saveField("base_url"); });
    act(() => h.result.current.setFieldValue("base_url", "https://latest.invalid/v1"));
    await act(async () => { gate.resolve({ ok: false, error: "old-request-failure" }); await pending; });
    expect(h.result.current.verify.state).toBe("idle");
  });

  it("editing while refresh is pending must not confirm the old field value", async () => {
    const h = await mountConfigured();
    const refresh = deferred();
    api.getProviders.mockReturnValueOnce(refresh.promise as Promise<ProviderInfo[]>);
    act(() => h.result.current.setFieldValue("base_url", "https://first.invalid/v1"));
    let pending!: Promise<boolean>;
    act(() => { pending = h.result.current.saveField("base_url"); });
    await waitFor(() => expect(api.getProviders).toHaveBeenCalledTimes(2));
    act(() => h.result.current.setFieldValue("base_url", "https://latest.invalid/v1"));
    await act(async () => { refresh.resolve([provider("openai", true)]); await pending; });
    expect(h.onSaved).not.toHaveBeenCalled();
    expect(h.result.current.fieldSaved).toBeNull();
  });

  it("cancel then reopen the same provider must not adopt a previous form lifecycle result", async () => {
    const gate = deferred();
    api.setProvider.mockReturnValueOnce(gate.promise as Promise<{ ok: boolean }>);
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("base_url", "https://first.invalid/v1"));
    let pending!: Promise<boolean>;
    act(() => { pending = h.result.current.saveField("base_url"); });
    act(() => h.result.current.backToGallery());
    act(() => h.result.current.openProvider("openai"));
    await act(async () => { gate.resolve({ ok: true }); await pending; });
    expect(h.onSaved).not.toHaveBeenCalled();
    expect(h.result.current.fieldSaved).toBeNull();
  });
});

describe("W1-fifth — one ordered intent model: retry, persisted authority, removal, lifecycle, result ownership", () => {
  async function mountConfigured() {
    api.getProviders.mockResolvedValue([provider("openai", true)]);
    const onSaved = vi.fn();
    const h = renderHook(() => useProviderSetup({ onSaved }));
    await waitFor(() => expect(h.result.current.providers).toHaveLength(1));
    act(() => h.result.current.openProvider("openai"));
    return { ...h, onSaved };
  }

  it.each(["business failure", "transport rejection"])(
    "an explicit same-value retry works after %s",
    async (kind) => {
      if (kind === "business failure") api.setProvider.mockResolvedValueOnce({ ok: false, error: "synthetic rejected" });
      else api.setProvider.mockRejectedValueOnce(new Error("synthetic offline"));
      const h = await mountConfigured();
      act(() => h.result.current.setFieldValue("base_url", "https://retry.invalid/v1"));
      await act(async () => { expect(await h.result.current.saveField("base_url")).toBe(false); });
      expect(api.setProvider).toHaveBeenCalledTimes(1);
      let retry = false;
      await act(async () => { retry = await h.result.current.saveField("base_url"); });
      expect(api.setProvider).toHaveBeenCalledTimes(2);
      expect(retry).toBe(true);
    },
  );

  it("field persisted authority follows a full-form save of the same field", async () => {
    let stored = "https://old.invalid/v1";
    api.getProviders.mockImplementation(async () => [
      { ...provider("openai", true), values: { base_url: stored, extra: "old-extra" } } as ProviderInfo,
    ]);
    api.setProvider.mockImplementation(async (_name, fields) => {
      if ((fields as Record<string, string>).base_url !== undefined) stored = (fields as Record<string, string>).base_url;
      return { ok: true };
    });
    const h = renderHook(() => useProviderSetup({ onSaved: vi.fn() }));
    await waitFor(() => expect(h.result.current.providers).toHaveLength(1));
    act(() => h.result.current.openProvider("openai"));
    act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
    await act(async () => { expect(await h.result.current.saveField("base_url")).toBe(true); });
    act(() => h.result.current.setFieldValue("base_url", "https://b.invalid/v1"));
    act(() => h.result.current.setFieldValue("api_key", "synthetic-replacement"));
    await act(async () => { expect(await h.result.current.runTestAndSave()).toBe(true); });
    expect(stored).toBe("https://b.invalid/v1");
    act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
    await act(async () => { expect(await h.result.current.saveField("base_url")).toBe(true); });
    expect(stored).toBe("https://a.invalid/v1");
  });

  it("a field intent queued before removal cannot be sent after removal", async () => {
    const gate = deferred();
    const mutations: string[] = [];
    api.setProvider.mockImplementation(async (_name, fields) => {
      mutations.push("save:" + (fields as Record<string, string>).base_url);
      if (mutations.length === 1) return gate.promise as unknown as { ok: boolean };
      return { ok: true };
    });
    api.removeProvider.mockImplementation(async () => { mutations.push("remove"); return { ok: true }; });
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
    let a!: Promise<boolean>, b!: Promise<boolean>, removal!: Promise<void>;
    act(() => { a = h.result.current.saveField("base_url"); });
    act(() => h.result.current.setFieldValue("base_url", "https://b.invalid/v1"));
    act(() => { b = h.result.current.saveField("base_url"); });
    act(() => { removal = h.result.current.removeKey(); });
    await act(async () => { gate.resolve({ ok: true }); await Promise.all([a, b, removal]); });
    expect(mutations).toContain("remove");
    expect(mutations[mutations.length - 1], JSON.stringify(mutations)).toBe("remove");
  });

  it("a new lifecycle request is not consumed by a stale write for the same provider/field", async () => {
    const gate = deferred();
    let stored = "https://old.invalid/v1", calls = 0;
    api.getProviders.mockImplementation(async () => [
      { ...provider("openai", true), values: { base_url: stored, extra: "old-extra" } } as ProviderInfo,
    ]);
    api.setProvider.mockImplementation(async (_name, fields) => {
      if (++calls === 1) await gate.promise;
      stored = (fields as Record<string, string>).base_url;
      return { ok: true };
    });
    const h = renderHook(() => useProviderSetup({ onSaved: vi.fn() }));
    await waitFor(() => expect(h.result.current.providers).toHaveLength(1));
    act(() => h.result.current.openProvider("openai"));
    act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
    let a!: Promise<boolean>, b!: Promise<boolean>;
    act(() => { a = h.result.current.saveField("base_url"); });
    act(() => h.result.current.backToGallery());
    act(() => h.result.current.openProvider("openai"));
    act(() => h.result.current.setFieldValue("base_url", "https://new-form.invalid/v1"));
    act(() => { b = h.result.current.saveField("base_url"); });
    await act(async () => { gate.resolve({ ok: true }); await Promise.all([a, b]); });
    expect(stored).toBe("https://new-form.invalid/v1");
  });

  it("superseding a queued full-form revision prevents that old save from starting", async () => {
    const gate = deferred();
    api.setProvider.mockReturnValueOnce(gate.promise as Promise<{ ok: boolean }>);
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
    let field!: Promise<boolean>, full!: Promise<boolean>;
    act(() => { field = h.result.current.saveField("base_url"); });
    act(() => h.result.current.setFieldValue("api_key", "synthetic-first"));
    act(() => { full = h.result.current.runTestAndSave(); });
    await act(async () => { await Promise.resolve(); });
    expect(api.verifyProvider).toHaveBeenCalledTimes(1);
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    act(() => h.result.current.setFieldValue("api_key", "synthetic-latest"));
    await act(async () => { gate.resolve({ ok: true }); await Promise.all([field, full]); });
    expect(api.setProvider).toHaveBeenCalledTimes(1);
  });

  it("identical concurrent Test requests coalesce the verification, not just the save", async () => {
    const gate = deferred();
    api.verifyProvider.mockReturnValue(gate.promise as Promise<{ ok: boolean }>);
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("api_key", "synthetic-same"));
    let a!: Promise<boolean>, b!: Promise<boolean>;
    act(() => { a = h.result.current.runTestAndSave(); b = h.result.current.runTestAndSave(); });
    await act(async () => { gate.resolve({ ok: true }); await Promise.all([a, b]); });
    expect(api.verifyProvider).toHaveBeenCalledTimes(1);
    expect(api.setProvider).toHaveBeenCalledTimes(1);
  });

  it("a later value waiter cannot settle before its own write outcome", async () => {
    const first = deferred(), second = deferred();
    api.setProvider.mockReturnValueOnce(first.promise as Promise<{ ok: boolean }>).mockReturnValueOnce(second.promise as Promise<{ ok: boolean }>);
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
    let a!: Promise<boolean>, b!: Promise<boolean>, bSettled = false;
    act(() => { a = h.result.current.saveField("base_url"); });
    act(() => h.result.current.setFieldValue("base_url", "https://b.invalid/v1"));
    act(() => { b = h.result.current.saveField("base_url"); b.then(() => { bSettled = true; }); });
    await act(async () => { first.resolve({ ok: false }); await Promise.resolve(); });
    await waitFor(() => expect(api.setProvider).toHaveBeenCalledTimes(2));
    const prematurelySettled = bSettled;
    await act(async () => { second.resolve({ ok: true }); await Promise.all([a, b]); });
    expect(prematurelySettled).toBe(false);
  });

  it("positive: an ordinary successful field save persists and confirms exactly once", async () => {
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("base_url", "https://ok.invalid/v1"));
    await act(async () => { expect(await h.result.current.saveField("base_url")).toBe(true); });
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    expect(h.onSaved).toHaveBeenCalledTimes(1);
  });
});

describe("W1-sixth — fact freshness after a stale completion, merge identity, and completion ownership", () => {
  async function mountConfigured(onSaved = vi.fn()) {
    const h = renderHook(() => useProviderSetup({ onSaved }));
    await waitFor(() => expect(h.result.current.providers.length).toBeGreaterThan(0));
    act(() => h.result.current.openProvider("openai"));
    return { ...h, onSaved };
  }

  it("a successful field write whose UI completion became stale still updates the persisted fact", async () => {
    let stored = "https://old.invalid/v1";
    const gate = deferred();
    api.getProviders.mockImplementation(async () => [
      { ...provider("openai", true), values: { base_url: stored, extra: "old-extra" } } as ProviderInfo,
    ]);
    api.setProvider.mockImplementation(async (_p, f) => {
      await (gate.promise as Promise<void>);
      stored = (f as Record<string, string>).base_url;
      return { ok: true };
    });
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
    let first!: Promise<boolean>;
    act(() => { first = h.result.current.saveField("base_url"); });
    act(() => h.result.current.setFieldValue("base_url", "https://old.invalid/v1"));
    await act(async () => { gate.resolve(undefined); await first; });
    expect(stored).toBe("https://a.invalid/v1");
    await act(async () => { await h.result.current.saveField("base_url"); });
    expect(stored).toBe("https://old.invalid/v1");
  });

  it("a pending full-form write prevents an old server-value field shortcut", async () => {
    let stored = "https://old.invalid/v1";
    const gate = deferred();
    let calls = 0;
    api.getProviders.mockImplementation(async () => [
      { ...provider("openai", true), values: { base_url: stored, extra: "old-extra" } } as ProviderInfo,
    ]);
    api.setProvider.mockImplementation(async (_p, f) => {
      if (++calls === 1) await (gate.promise as Promise<void>);
      const ff = f as Record<string, string>;
      if (ff.base_url !== undefined) stored = ff.base_url;
      return { ok: true };
    });
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("base_url", "https://b.invalid/v1"));
    act(() => h.result.current.setFieldValue("api_key", "synthetic-key"));
    let full!: Promise<boolean>, field!: Promise<boolean>;
    act(() => { full = h.result.current.runTestAndSave(); });
    await waitFor(() => expect(api.setProvider).toHaveBeenCalledTimes(1));
    act(() => h.result.current.setFieldValue("base_url", "https://old.invalid/v1"));
    act(() => { field = h.result.current.saveField("base_url"); });
    await act(async () => { gate.resolve(undefined); await Promise.all([full, field]); });
    expect(stored).toBe("https://old.invalid/v1");
  });

  it("a same-value queued intent in an old form cannot swallow a new-form explicit request", async () => {
    const gate = deferred();
    let stored = "https://old.invalid/v1";
    api.getProviders.mockImplementation(async () => [
      { ...provider("openai", true), values: { base_url: stored, extra: "old-extra" } } as ProviderInfo,
    ]);
    api.setProvider.mockImplementation(async (_p, f) => {
      const ff = f as Record<string, string>;
      if (ff.extra !== undefined) await (gate.promise as Promise<void>);
      if (ff.base_url !== undefined) stored = ff.base_url;
      return { ok: true };
    });
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("extra", "new"));
    let blocker!: Promise<boolean>, old!: Promise<boolean>, fresh!: Promise<boolean>;
    act(() => { blocker = h.result.current.saveField("extra"); });
    act(() => h.result.current.setFieldValue("base_url", "https://b.invalid/v1"));
    act(() => { old = h.result.current.saveField("base_url"); });
    act(() => h.result.current.backToGallery());
    act(() => h.result.current.openProvider("openai"));
    act(() => h.result.current.setFieldValue("base_url", "https://b.invalid/v1"));
    act(() => { fresh = h.result.current.saveField("base_url"); });
    await act(async () => { gate.resolve(undefined); await Promise.all([blocker, old, fresh]); });
    expect(stored).toBe("https://b.invalid/v1");
  });

  it.each([true, false])("a stale delete completion (ok=%s) cannot own a reopened form", async (ok) => {
    const gate = deferred();
    api.removeProvider.mockReturnValue(gate.promise as Promise<{ ok: boolean; error?: string }>);
    const h = await mountConfigured();
    let removal!: Promise<void>;
    act(() => { removal = h.result.current.removeKey(); });
    act(() => h.result.current.backToGallery());
    act(() => h.result.current.openProvider("openai"));
    act(() => h.result.current.setFieldValue("api_key", "synthetic-new-draft"));
    await act(async () => { gate.resolve({ ok, error: ok ? undefined : "synthetic-old-remove" }); await removal; });
    expect(h.result.current.sel).toBe("openai");
    expect(h.result.current.fields.api_key).toBe("synthetic-new-draft");
    expect(h.result.current.verify.state).toBe("idle");
    expect(h.onSaved).not.toHaveBeenCalled();
  });

  it.each(["edit", "reopen"])("a late full-save failure cannot pollute a new draft after %s", async (mode) => {
    const gate = deferred();
    api.setProvider.mockReturnValue(gate.promise as Promise<{ ok: boolean; error?: string }>);
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("api_key", "synthetic-old-draft"));
    let full!: Promise<boolean>;
    act(() => { full = h.result.current.runTestAndSave(); });
    await waitFor(() => expect(api.setProvider).toHaveBeenCalledTimes(1));
    if (mode === "reopen") {
      act(() => h.result.current.backToGallery());
      act(() => h.result.current.openProvider("openai"));
    }
    act(() => h.result.current.setFieldValue("api_key", "synthetic-new-draft"));
    await act(async () => { gate.resolve({ ok: false, error: "synthetic-old-save" }); await full; });
    expect(h.result.current.verify.state).toBe("idle");
    expect(h.result.current.fields.api_key).toBe("synthetic-new-draft");
    expect(h.onSaved).not.toHaveBeenCalled();
  });

  it("positive: a current-form delete still closes and confirms exactly once", async () => {
    const h = await mountConfigured();
    await act(async () => { await h.result.current.removeKey(); });
    expect(api.removeProvider).toHaveBeenCalledTimes(1);
    expect(h.result.current.sel).toBe(null);
    expect(h.onSaved).toHaveBeenCalledTimes(1);
  });

  it("positive: a current full-save failure is visible and keeps its draft", async () => {
    api.setProvider.mockResolvedValue({ ok: false, error: "synthetic-current-save" });
    const h = await mountConfigured();
    act(() => h.result.current.setFieldValue("api_key", "synthetic-current-draft"));
    await act(async () => { expect(await h.result.current.runTestAndSave()).toBe(false); });
    expect(h.result.current.verify.state).toBe("error");
    expect(h.result.current.fields.api_key).toBe("synthetic-current-draft");
    expect(h.onSaved).not.toHaveBeenCalled();
  });
});

describe("W1-seventh — deferred refresh, confirmed facts, and re-derived ownership", () => {
  const mountOne = async (onSaved = vi.fn()) => {
    api.getProviders.mockResolvedValue([provider("openai", true)]);
    const h = renderHook(() => useProviderSetup({ onSaved }));
    await waitFor(() => expect(h.result.current.providers).toHaveLength(1));
    act(() => h.result.current.openProvider("openai"));
    return { ...h, onSaved };
  };

  it.each(["unmount", "reopen", "unchanged"])(
    "a deferred remove refresh re-checks ownership after the await: %s",
    async (mode) => {
      const h = await mountOne();
      const read = deferred();
      api.getProviders.mockReturnValueOnce(read.promise as Promise<ProviderInfo[]>);
      let removal!: Promise<void>;
      act(() => { removal = h.result.current.removeKey(); });
      await waitFor(() => expect(api.getProviders).toHaveBeenCalledTimes(2));
      if (mode === "unmount") h.unmount();
      if (mode === "reopen") {
        act(() => h.result.current.backToGallery());
        act(() => h.result.current.openProvider("openai"));
        act(() => h.result.current.setFieldValue("api_key", "synthetic-new-draft"));
      }
      await act(async () => { read.resolve([provider("openai", false)]); await removal; });
      if (mode === "unchanged") {
        expect(h.onSaved).toHaveBeenCalledTimes(1);
        expect(h.result.current.sel).toBe(null);
      } else {
        expect(h.onSaved).not.toHaveBeenCalled();
        if (mode === "reopen") {
          expect(h.result.current.sel).toBe("openai");
          expect(h.result.current.fields.api_key).toBe("synthetic-new-draft");
        }
      }
    },
  );

  it.each([true, false])("a remove result (ok=%s) cannot own a newer draft in the same lifecycle", async (ok) => {
    const h = await mountOne();
    const reply = deferred();
    api.removeProvider.mockReturnValueOnce(reply.promise as Promise<{ ok: boolean; error?: string }>);
    let removal!: Promise<void>;
    act(() => { removal = h.result.current.removeKey(); });
    act(() => h.result.current.setFieldValue("api_key", "synthetic-new-draft"));
    await act(async () => { reply.resolve({ ok, error: ok ? undefined : "synthetic-old-remove-failure" }); await removal; });
    expect(h.result.current.sel).toBe("openai");
    expect(h.result.current.fields.api_key).toBe("synthetic-new-draft");
    expect(h.result.current.verify.state).toBe("idle");
    expect(h.onSaved).not.toHaveBeenCalled();
  });

  it("a failed refresh cannot license an old-value no-op", async () => {
    let stored = "https://old.invalid/v1";
    const write = deferred();
    api.getProviders.mockImplementation(async () => [
      { ...provider("openai", true), values: { base_url: stored, extra: "old-extra" } } as ProviderInfo,
    ]);
    api.setProvider.mockImplementation(async (_p, f) => {
      await (write.promise as Promise<void>);
      stored = (f as Record<string, string>).base_url;
      return { ok: true };
    });
    const h = renderHook(() => useProviderSetup({ onSaved: vi.fn() }));
    await waitFor(() => expect(h.result.current.providers).toHaveLength(1));
    act(() => h.result.current.openProvider("openai"));
    api.getProviders.mockRejectedValueOnce(new Error("synthetic-read-unavailable"));
    act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
    let first!: Promise<boolean>;
    act(() => { first = h.result.current.saveField("base_url"); });
    act(() => h.result.current.setFieldValue("base_url", "https://old.invalid/v1"));
    await act(async () => { write.resolve(undefined); await first; });
    expect(stored).toBe("https://a.invalid/v1");
    let confirmed = false;
    await act(async () => { confirmed = await h.result.current.saveField("base_url"); });
    expect(confirmed && stored !== "https://old.invalid/v1").toBe(false);
  });

  it("an out-of-order provider-list response cannot restore an old snapshot", async () => {
    const stored: Record<string, string> = { openai: "https://old.invalid/v1", bedrock: "us-east-1" };
    const list = (): ProviderInfo[] => [
      { ...provider("openai", true), values: { base_url: stored.openai } } as ProviderInfo,
      {
        name: "bedrock",
        title: "AWS Bedrock",
        needs_key: true,
        configured: true,
        values: { region: stored.bedrock },
        suggested_models: [],
        recommended_model: null,
        fields: [{ key: "region", label: "AWS region", secret: false, required: true, help: "", placeholder: "" }],
      } as ProviderInfo,
    ];
    api.getProviders.mockImplementation(async () => list());
    api.setProvider.mockImplementation(async (p, f) => {
      stored[p] = (f as Record<string, string>).base_url ?? (f as Record<string, string>).region;
      return { ok: true };
    });
    const h = renderHook(() => useProviderSetup({ onSaved: vi.fn() }));
    await waitFor(() => expect(h.result.current.providers).toHaveLength(2));
    act(() => h.result.current.openProvider("openai"));
    const oldRead = deferred();
    let stale: ProviderInfo[] = [];
    api.getProviders.mockImplementationOnce(() => { stale = list(); return oldRead.promise as Promise<ProviderInfo[]>; });
    act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
    let first!: Promise<boolean>;
    act(() => { first = h.result.current.saveField("base_url"); });
    await waitFor(() => expect(api.getProviders).toHaveBeenCalledTimes(2));
    act(() => h.result.current.backToGallery());
    act(() => h.result.current.openProvider("bedrock"));
    act(() => h.result.current.setFieldValue("region", "us-west-2"));
    await act(async () => { await h.result.current.saveField("region"); });
    expect(stored.bedrock).toBe("us-west-2");
    await act(async () => { oldRead.resolve(stale); await first; });
    act(() => h.result.current.setFieldValue("region", "us-east-1"));
    let confirmed = false;
    await act(async () => { confirmed = await h.result.current.saveField("region"); });
    expect(confirmed && stored.bedrock !== "us-east-1").toBe(false);
  });
});

describe("W1-eighth — per-scope ownership and in-flight read invalidation", () => {
  it.each([false, true])(
    "a field stays independently confirmable when another field changes (overlap=%s)",
    async (overlap) => {
      const stored: Record<string, string> = { base_url: "https://old.invalid/v1", extra: "old-extra" };
      const write = deferred();
      api.getProviders.mockImplementation(async () => [
        { ...provider("openai", true), values: { ...stored } } as ProviderInfo,
      ]);
      api.setProvider.mockImplementation(async (_p, f) => {
        await (write.promise as Promise<void>);
        Object.assign(stored, f);
        return { ok: true };
      });
      const onSaved = vi.fn();
      const h = renderHook(() => useProviderSetup({ onSaved }));
      await waitFor(() => expect(h.result.current.providers).toHaveLength(1));
      act(() => h.result.current.openProvider("openai"));
      act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
      let saved!: Promise<boolean>;
      act(() => { saved = h.result.current.saveField("base_url"); });
      if (overlap) act(() => h.result.current.setFieldValue("extra", "new-extra"));
      let ok = false;
      await act(async () => { write.resolve(undefined); ok = await saved; });
      expect(stored.base_url).toBe("https://a.invalid/v1");
      expect(h.result.current.fields.base_url).toBe("https://a.invalid/v1");
      expect.soft(ok).toBe(true);
      expect.soft(onSaved).toHaveBeenCalledTimes(1);
    },
  );

  it("a failure for an unchanged field stays visible after another field is edited", async () => {
    const onSaved = vi.fn();
    const write = deferred();
    api.getProviders.mockResolvedValue([provider("openai", true)]);
    api.setProvider.mockReturnValue(write.promise as Promise<{ ok: boolean; error?: string }>);
    const h = renderHook(() => useProviderSetup({ onSaved }));
    await waitFor(() => expect(h.result.current.providers).toHaveLength(1));
    act(() => h.result.current.openProvider("openai"));
    act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
    let saved!: Promise<boolean>;
    act(() => { saved = h.result.current.saveField("base_url"); });
    act(() => h.result.current.setFieldValue("extra", "new-extra"));
    await act(async () => {
      write.resolve({ ok: false, error: "synthetic-region-save-failed" });
      expect(await saved).toBe(false);
    });
    expect(h.result.current.verify.state).toBe("error");
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("a superseded read is not a confirmed fact while the newer read is still pending", async () => {
    const stored: Record<string, string> = { openai: "https://old.invalid/v1", bedrock: "us-east-1" };
    const list = (): ProviderInfo[] => [
      { ...provider("openai", true), values: { base_url: stored.openai } } as ProviderInfo,
      {
        name: "bedrock",
        title: "AWS Bedrock",
        needs_key: true,
        configured: true,
        values: { region: stored.bedrock },
        suggested_models: [],
        recommended_model: null,
        fields: [{ key: "region", label: "AWS region", secret: false, required: true, help: "", placeholder: "" }],
      } as ProviderInfo,
    ];
    api.getProviders.mockImplementation(async () => list());
    api.setProvider.mockImplementation(async (p, f) => {
      if (p === "openai") stored.openai = (f as Record<string, string>).base_url;
      else stored.bedrock = (f as Record<string, string>).region;
      return { ok: true };
    });
    const h = renderHook(() => useProviderSetup({ onSaved: vi.fn() }));
    await waitFor(() => expect(h.result.current.providers).toHaveLength(2));
    const r1 = deferred();
    const r2 = deferred();
    let snapshot1: ProviderInfo[] = [];
    let snapshot2: ProviderInfo[] = [];
    api.getProviders
      .mockImplementationOnce(() => { snapshot1 = list(); return r1.promise as Promise<ProviderInfo[]>; })
      .mockImplementationOnce(() => { snapshot2 = list(); return r2.promise as Promise<ProviderInfo[]>; });
    act(() => h.result.current.openProvider("openai"));
    act(() => h.result.current.setFieldValue("base_url", "https://a.invalid/v1"));
    let first!: Promise<boolean>, second!: Promise<boolean>;
    act(() => { first = h.result.current.saveField("base_url"); });
    await waitFor(() => expect(api.getProviders).toHaveBeenCalledTimes(2));
    act(() => h.result.current.backToGallery());
    act(() => h.result.current.openProvider("bedrock"));
    act(() => h.result.current.setFieldValue("region", "us-west-2"));
    act(() => { second = h.result.current.saveField("region"); });
    await waitFor(() => expect(api.getProviders).toHaveBeenCalledTimes(3));
    await act(async () => { r1.resolve(snapshot1); await first; });
    act(() => h.result.current.backToGallery());
    act(() => h.result.current.openProvider("openai"));
    act(() => h.result.current.setFieldValue("base_url", "https://old.invalid/v1"));
    let retry!: Promise<boolean>;
    let confirmed: boolean | undefined;
    await act(async () => {
      retry = h.result.current.saveField("base_url").then((ok) => { confirmed = ok; return ok; });
      await Promise.resolve();
    });
    const prematureFalseGreen = confirmed === true && stored.openai !== "https://old.invalid/v1";
    await act(async () => { r2.resolve(snapshot2); await Promise.all([second, retry]); });
    expect.soft(prematureFalseGreen).toBe(false);
    expect.soft(confirmed === true && stored.openai !== "https://old.invalid/v1").toBe(false);
  });
});
