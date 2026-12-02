// W1 model-setup save chain: the real useProviderSetup hook must only report
// "verified & saved" when the save actually succeeded. A swallowed setProvider
// rejection, an HTTP failure, or a late result from an earlier provider must not
// fire onSaved / clear drafts / auto-return. We drive the REAL hook (not a fake
// stub) with the api module mocked so no network is touched.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { useProviderSetup } from "./ProviderSetup";
import type { ProviderInfo } from "../api";
import { initI18n } from "../i18n";

vi.mock("../tauri", () => ({ openExternal: vi.fn() }));
initI18n();

const OPENAI: ProviderInfo = {
  name: "openai",
  title: "OpenAI",
  needs_key: true,
  configured: false,
  values: {},
  suggested_models: ["gpt-5.6-sol"],
  recommended_model: "gpt-5.6-sol",
  fields: [
    { key: "api_key", label: "API key", secret: true, required: true, help: "", placeholder: "sk-…" },
  ],
};

const apiActions = vi.hoisted(() => ({
  getProviders: vi.fn(),
  setProvider: vi.fn(),
  verifyProvider: vi.fn(),
  removeProvider: vi.fn(),
}));

vi.mock("../api", () => ({
  getProviders: apiActions.getProviders,
  setProvider: apiActions.setProvider,
  verifyProvider: apiActions.verifyProvider,
  removeProvider: apiActions.removeProvider,
  detectProvider: () => null,
}));

afterEach(cleanup);

beforeEach(() => {
  apiActions.getProviders.mockReset();
  apiActions.setProvider.mockReset();
  apiActions.verifyProvider.mockReset();
  apiActions.removeProvider.mockReset();
  apiActions.getProviders.mockResolvedValue([OPENAI]);
  apiActions.setProvider.mockResolvedValue({ ok: true });
  apiActions.verifyProvider.mockResolvedValue({ ok: true });
});

async function mount() {
  const onSaved = vi.fn();
  const hook = renderHook(() => useProviderSetup({ onSaved }));
  const result = hook.result;
  await waitFor(() => expect(apiActions.getProviders).toHaveBeenCalled());
  const ps = result.current;
  await act(async () => {
    ps.openProvider("openai");
    ps.setFieldValue("api_key", "sk-test");
  });
  return { result, onSaved, unmount: hook.unmount };
}

describe("useProviderSetup runTestAndSave — real save path", () => {
  it("does not fire onSaved when the save returns a business rejection", async () => {
    apiActions.verifyProvider.mockResolvedValue({ ok: true });
    apiActions.setProvider.mockResolvedValue({ ok: false, error: "missing: API key" });
    const { result, onSaved } = await mount();

    let okResult = false;
    await act(async () => {
      okResult = await result.current.runTestAndSave();
    });
    expect(okResult).toBe(false);
    expect(result.current.verify.state).toBe("error");
    expect(result.current.dirty).toBe(true); // draft kept — not "saved"
    expect(apiActions.setProvider).toHaveBeenCalledTimes(1);
    // onSaved was NOT fired: captured through the hook's own opts.
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("does not fire onSaved when the save call rejects", async () => {
    apiActions.verifyProvider.mockResolvedValue({ ok: true });
    apiActions.setProvider.mockRejectedValue(new Error("http 500"));
    const { result, onSaved } = await mount();

    let okResult = true;
    await act(async () => {
      okResult = await result.current.runTestAndSave();
    });
    expect(okResult).toBe(false);
    expect(result.current.verify.state).toBe("error");
    expect(result.current.dirty).toBe(true);
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("reports verified & saved and clears drafts on a true save success", async () => {
    apiActions.verifyProvider.mockResolvedValue({ ok: true });
    apiActions.setProvider.mockResolvedValue({ ok: true, provider: "openai" });
    const { result, onSaved } = await mount();

    let okResult = false;
    await act(async () => {
      okResult = await result.current.runTestAndSave();
    });
    expect(okResult).toBe(true);
    expect(result.current.verify.state).toBe("ok");
    expect(result.current.dirty).toBe(false);
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("a verify failure never reaches the save path", async () => {
    apiActions.verifyProvider.mockResolvedValue({ ok: false, error: "Invalid API key." });
    const { result, onSaved } = await mount();

    let okResult = true;
    await act(async () => {
      okResult = await result.current.runTestAndSave();
    });
    expect(okResult).toBe(false);
    expect(apiActions.setProvider).not.toHaveBeenCalled();
    expect(result.current.verify.state).toBe("error");
    expect(result.current.dirty).toBe(true);
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("unmounting while a save is in flight suppresses the completion callback", async () => {
    const d = deferred();
    apiActions.verifyProvider.mockResolvedValue({ ok: true });
    apiActions.setProvider.mockReturnValue(d.promise as Promise<{ ok: boolean }>);
    const { result, onSaved, unmount } = await mount();
    let pending!: Promise<boolean>;
    await act(async () => { pending = result.current.runTestAndSave(); });
    await waitFor(() => expect(apiActions.setProvider).toHaveBeenCalledTimes(1));
    unmount();
    await act(async () => { d.resolve({ ok: true }); await pending; });
    expect(onSaved).not.toHaveBeenCalled();
  });
});

const deferred = () => {
  let resolve!: (v: unknown) => void;
  const promise = new Promise<unknown>((r) => { resolve = r; });
  return { promise, resolve };
};
