// W1 R4 — Onboarding advance must apply the same save contract to a dirty provider form
// (whether configured or not): a failed save, or a stale(verified-then-cancelled) round
// trip, must NOT advance. The REAL useProviderSetup runs inside the component; only the
// provider API, connector API, i18n and unrelated subcomponents are mocked.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Onboarding } from "./Onboarding";
import type { ProviderInfo } from "../api";

const provider = (name: string, configured = false): ProviderInfo => ({
  name,
  title: name,
  needs_key: true,
  configured,
  values: {},
  suggested_models: [],
  recommended_model: null,
  fields: [{ key: "api_key", label: "API key", secret: true, required: true, help: "", placeholder: "sk-…" }],
});

const providerWithEndpoint = (configured = false): ProviderInfo => ({
  name: "openai",
  title: "OpenAI",
  needs_key: true,
  configured,
  values: { base_url: "https://old.invalid/v1" },
  suggested_models: [],
  recommended_model: null,
  fields: [
    { key: "api_key", label: "API key", secret: true, required: true, help: "", placeholder: "" },
    { key: "base_url", label: "Endpoint", secret: false, required: false, help: "", placeholder: "" },
  ],
});

const api = vi.hoisted(() => ({
  getProviders: vi.fn(),
  setProvider: vi.fn(),
  verifyProvider: vi.fn(),
  removeProvider: vi.fn(),
  getConnectors: vi.fn(),
  connectManaged: vi.fn(),
  setOnboarded: vi.fn(),
  setDefaultModel: vi.fn(),
}));

vi.mock("../api", () => ({
  getProviders: api.getProviders,
  setProvider: api.setProvider,
  verifyProvider: api.verifyProvider,
  removeProvider: api.removeProvider,
  getConnectors: api.getConnectors,
  connectManaged: api.connectManaged,
  setOnboarded: api.setOnboarded,
  setDefaultModel: api.setDefaultModel,
}));

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (k: string) => k }) }));
vi.mock("./LocalSetup", () => ({ LocalSetup: () => null }));
vi.mock("../connectors/ConnectorIcon", () => ({ ConnectorBadge: () => null }));
vi.mock("../tauri", () => ({ chooseFolder: vi.fn(async () => null), openExternal: vi.fn(), isTauri: () => true, platformOS: () => "macos" }));
vi.mock("./AutomationQuickstart", () => ({ Spinner: () => <span>…</span> }));
vi.mock("../providers/logos", () => ({
  PROVIDER_LOGOS: {},
  providerRank: () => 0,
}));

const deferred = () => {
  let resolve!: (v: unknown) => void;
  const promise = new Promise<unknown>((r) => { resolve = r; });
  return { promise, resolve };
};

afterEach(cleanup);

beforeEach(() => {
  vi.clearAllMocks();
  api.getProviders.mockResolvedValue([provider("openai")]);
  api.verifyProvider.mockResolvedValue({ ok: true });
  api.setProvider.mockResolvedValue({ ok: true });
  api.getConnectors.mockResolvedValue([]);
  api.connectManaged.mockResolvedValue({ ok: true });
  api.setOnboarded.mockResolvedValue({ ok: true });
  api.setDefaultModel.mockResolvedValue({ ok: true });
});

async function renderOnboarding() {
  const onDone = vi.fn();
  render(<Onboarding onDone={onDone} />);
  // step 0: open the provider form and type a key → dirty form, Next enabled.
  await waitFor(() => expect(api.getProviders).toHaveBeenCalled());
  fireEvent.click(screen.getByTestId("ob-cloud-run"));
  fireEvent.click(await screen.findByTestId("ob-provider-openai"));
  fireEvent.change(screen.getByTestId("ob-field-api_key"), { target: { value: "sk-test" } });
  return { onDone };
}

describe("Onboarding advance + provider save contract", () => {
  it("save rejection blocks advancing from a dirty unconfigured form", async () => {
    api.verifyProvider.mockResolvedValue({ ok: true });
    api.setProvider.mockResolvedValue({ ok: false, error: "missing: API key" });
    await renderOnboarding();
    fireEvent.click(screen.getByTestId("ob-continue"));
    await waitFor(() => expect(api.setProvider).toHaveBeenCalled());
    // Stays on step 0 (form still visible, no tools step).
    expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
    expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
  });

  it("late verify after back/cancel does not advance", async () => {
    const d = deferred();
    api.verifyProvider.mockReturnValue(d.promise as Promise<{ ok: boolean }>);
    await renderOnboarding();
    fireEvent.click(screen.getByTestId("ob-continue"));
    fireEvent.click(screen.getByTestId("ob-back"));
    await waitFor(() => expect(api.verifyProvider).toHaveBeenCalled());
    await waitFor(() => d.resolve({ ok: true }));
    await new Promise((r) => setTimeout(r, 20));
    expect(api.setProvider).not.toHaveBeenCalled();
    expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
    expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
  });

  it("configured dirty endpoint must wait for its blur save before advancing", async () => {
    // W1-second F2: an already-configured account editing only a non-secret field (its key is
    // hidden, so the field sits empty) must still conclude that save before moving on — and
    // must not double-submit the modification that the blur-save is already carrying.
    const d = deferred();
    api.setProvider.mockReturnValue(d.promise as Promise<{ ok: boolean }>);
    api.getProviders.mockResolvedValue([providerWithEndpoint(true)]);
    render(<Onboarding onDone={vi.fn()} />);
    await waitFor(() => expect(api.getProviders).toHaveBeenCalled());
    if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

    await screen.findByTestId("ob-provider-openai");
    fireEvent.click(screen.getByTestId("ob-provider-openai"));
    fireEvent.click(screen.getByTestId("ob-endpoint-link"));
    const field = screen.getByTestId("ob-field-base_url");
    fireEvent.change(field, { target: { value: "https://revised.invalid/v1" } });
    fireEvent.blur(field);
    expect(api.setProvider).toHaveBeenCalledTimes(1); // the blur-save is in flight
    await act(async () => {
      fireEvent.click(screen.getByTestId("ob-continue"));
      await Promise.resolve();
    });
    // still waiting on the unresolved save: no advance, no connectors poll, no second submit
    expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
    expect(api.getConnectors).not.toHaveBeenCalled();
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    await act(async () => d.resolve({ ok: false, error: "synthetic-reject" }));
    expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
  });

  it("configured dirty endpoint continues only after its blur save succeeds", async () => {
    const d = deferred();
    api.setProvider.mockReturnValue(d.promise as Promise<{ ok: boolean }>);
    api.getProviders.mockResolvedValue([providerWithEndpoint(true)]);
    render(<Onboarding onDone={vi.fn()} />);
    await waitFor(() => expect(api.getProviders).toHaveBeenCalled());
    if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

    await screen.findByTestId("ob-provider-openai");
    fireEvent.click(screen.getByTestId("ob-provider-openai"));
    fireEvent.click(screen.getByTestId("ob-endpoint-link"));
    const field = screen.getByTestId("ob-field-base_url");
    fireEvent.change(field, { target: { value: "https://revised.invalid/v1" } });
    fireEvent.blur(field);
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    await act(async () => {
      fireEvent.click(screen.getByTestId("ob-continue"));
      await Promise.resolve();
    });
    expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
    await act(async () => d.resolve({ ok: true }));
    await screen.findByTestId("ob-step-workspace");
    expect(api.setProvider).toHaveBeenCalledTimes(1); // still exactly one save
  });

  it("configured dirty endpoint with no blur saves non-secret edits directly on Continue", async () => {
    // Continue without blur-save: the change must be persisted without re-verifying or
    // re-asking for the stored key — the non-generating check must not force re-entry.
    api.getProviders.mockResolvedValue([providerWithEndpoint(true)]);
    render(<Onboarding onDone={vi.fn()} />);
    await waitFor(() => expect(api.getProviders).toHaveBeenCalled());
    if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

    await screen.findByTestId("ob-provider-openai");
    fireEvent.click(screen.getByTestId("ob-provider-openai"));
    fireEvent.click(screen.getByTestId("ob-endpoint-link"));
    fireEvent.change(screen.getByTestId("ob-field-base_url"), { target: { value: "https://revised.invalid/v1" } });
    await act(async () => {
      fireEvent.click(screen.getByTestId("ob-continue"));
    });
    expect(api.verifyProvider).not.toHaveBeenCalled();
    await screen.findByTestId("ob-step-workspace");
    expect(api.setProvider).toHaveBeenCalledTimes(1);
  });

  it("reopening a dirty secret draft must save that secret before advancing", async () => {
    // W1-third G3: a restored unsaved key is a genuine edit, NOT a persisted baseline — Next
    // must verify+save it (0 saves means the draft silently skipped persistence).
    api.getProviders.mockResolvedValue([provider("openai", true)]);
    render(<Onboarding onDone={vi.fn()} />);
    await waitFor(() => expect(api.getProviders).toHaveBeenCalled());
    if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

    await screen.findByTestId("ob-provider-openai");
    fireEvent.click(screen.getByTestId("ob-provider-openai"));
    fireEvent.change(screen.getByTestId("ob-field-api_key"), { target: { value: "synthetic-replacement" } });
    fireEvent.click(screen.getByTestId("ob-back"));
    fireEvent.click(screen.getByTestId("ob-provider-openai"));
    expect((screen.getByTestId("ob-field-api_key") as HTMLInputElement).value).toBe("synthetic-replacement");
    await act(async () => {
      fireEvent.click(screen.getByTestId("ob-continue"));
    });
    await screen.findByTestId("ob-step-workspace");
    expect(api.setProvider).toHaveBeenCalledWith("openai", expect.objectContaining({ api_key: "synthetic-replacement" }));
  });

  it("Next cannot complete the current draft when it was edited during the preceding save refresh", async () => {
    // W1-fourth H3: a save that succeeds while the user edits a field during its refresh must
    // NOT be treated as this draft's conclusion.
    api.getProviders.mockResolvedValue([providerWithEndpoint(true)]);
    render(<Onboarding onDone={vi.fn()} />);
    await waitFor(() => expect(api.getProviders).toHaveBeenCalled());
    if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

    await screen.findByTestId("ob-provider-openai");
    fireEvent.click(screen.getByTestId("ob-provider-openai"));
    fireEvent.click(screen.getByTestId("ob-endpoint-link"));
    const field = screen.getByTestId("ob-field-base_url");
    const refresh = deferred();
    api.getProviders.mockReturnValueOnce(refresh.promise as Promise<ProviderInfo[]>);
    fireEvent.change(field, { target: { value: "https://first.invalid/v1" } });
    fireEvent.click(screen.getByTestId("ob-continue"));
    await waitFor(() => expect(api.getProviders).toHaveBeenCalledTimes(2));
    fireEvent.change(field, { target: { value: "https://latest.invalid/v1" } });
    await act(async () => { refresh.resolve([providerWithEndpoint(true)]); });
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
    expect(api.getConnectors).not.toHaveBeenCalled();
  });

  it("Next cannot treat undo-to-stored as no work while an opposite blur write is pending", async () => {
    // W1-fourth H1: after undo back to the stored value, the earlier opposite write is still
    // pending — Next must wait for the draft to converge, not skip saving.
    api.getProviders.mockResolvedValue([providerWithEndpoint(true)]);
    render(<Onboarding onDone={vi.fn()} />);
    await waitFor(() => expect(api.getProviders).toHaveBeenCalled());
    if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

    await screen.findByTestId("ob-provider-openai");
    fireEvent.click(screen.getByTestId("ob-provider-openai"));
    fireEvent.click(screen.getByTestId("ob-endpoint-link"));
    const field = screen.getByTestId("ob-field-base_url");
    const gate = deferred();
    api.setProvider.mockReturnValueOnce(gate.promise as Promise<{ ok: boolean }>);
    fireEvent.change(field, { target: { value: "https://first.invalid/v1" } });
    fireEvent.blur(field);
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    fireEvent.change(field, { target: { value: "https://old.invalid/v1" } });
    await act(async () => { fireEvent.click(screen.getByTestId("ob-continue")); });
    expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
    expect(api.getConnectors).not.toHaveBeenCalled();
    await act(async () => { gate.resolve({ ok: true }); });
  });
});
describe("W1-fifth — real Onboarding consumer: retry after failure and field/full-form alternation", () => {
  it("a failed save can be retried by pressing Next again", async () => {
    api.setProvider.mockResolvedValueOnce({ ok: false, error: "synthetic-reject" }).mockResolvedValue({ ok: true });
    await renderOnboarding();
    fireEvent.click(screen.getByTestId("ob-continue"));
    await screen.findByText("synthetic-reject");
    expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    await act(async () => { fireEvent.click(screen.getByTestId("ob-continue")); });
    await screen.findByTestId("ob-step-workspace");
    expect(api.setProvider).toHaveBeenCalledTimes(2);
  });

  it("a field save followed by a failing full-form save keeps Next from completing", async () => {
    api.getProviders.mockResolvedValue([providerWithEndpoint(true)]);
    render(<Onboarding onDone={vi.fn()} />);
    await waitFor(() => expect(api.getProviders).toHaveBeenCalled());
    if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

    await screen.findByTestId("ob-provider-openai");
    fireEvent.click(screen.getByTestId("ob-provider-openai"));
    fireEvent.click(screen.getByTestId("ob-endpoint-link"));
    const endpoint = screen.getByTestId("ob-field-base_url");
    fireEvent.change(endpoint, { target: { value: "https://revised.invalid/v1" } });
    fireEvent.blur(endpoint); // field save (succeeds)
    await act(async () => { await Promise.resolve(); });
    // Change the secret → Next runs the full-form save, which fails: must not advance.
    api.setProvider.mockResolvedValue({ ok: false, error: "synthetic-reject" });
    fireEvent.change(screen.getByTestId("ob-field-api_key"), { target: { value: "synthetic-latest" } });
    await act(async () => { fireEvent.click(screen.getByTestId("ob-continue")); });
    await screen.findByText("synthetic-reject");
    expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
    expect(api.getConnectors).not.toHaveBeenCalled();
  });
});

describe("W1-sixth — real Onboarding consumer: persisted fact after a stale successful blur", () => {
  it("Next saves the current value after an obsolete successful blur changed persistence", async () => {
    let stored = "https://old.invalid/v1";
    const gate = deferred();
    api.getProviders.mockImplementation(async () => [
      { ...providerWithEndpoint(true), values: { base_url: stored } } as ProviderInfo,
    ]);
    api.setProvider.mockImplementation(async (_p, f) => {
      await (gate.promise as Promise<void>);
      const ff = f as Record<string, string>;
      if (ff.base_url !== undefined) stored = ff.base_url;
      return { ok: true };
    });
    render(<Onboarding onDone={vi.fn()} />);
    await waitFor(() => expect(api.getProviders).toHaveBeenCalled());
    if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

    await screen.findByTestId("ob-provider-openai");
    fireEvent.click(screen.getByTestId("ob-provider-openai"));
    fireEvent.click(screen.getByTestId("ob-endpoint-link"));
    const field = screen.getByTestId("ob-field-base_url");
    fireEvent.change(field, { target: { value: "https://a.invalid/v1" } });
    fireEvent.blur(field);
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    fireEvent.change(field, { target: { value: "https://old.invalid/v1" } });
    await act(async () => { gate.resolve(undefined); await Promise.resolve(); });
    expect(stored).toBe("https://a.invalid/v1");
    await act(async () => { fireEvent.click(screen.getByTestId("ob-continue")); });
    await screen.findByTestId("ob-step-workspace");
    expect(stored).toBe("https://old.invalid/v1");
  });
});

describe("W1-seventh — real Onboarding consumer: confirmed fact and the sent full-form writer", () => {
  it("Next cannot accept an obsolete server reading after a failed refresh", async () => {
    let stored = "https://old.invalid/v1";
    const write = deferred();
    api.getProviders.mockImplementation(async () => [
      { ...providerWithEndpoint(true), values: { base_url: stored } } as ProviderInfo,
    ]);
    api.setProvider.mockImplementation(async (_p, f) => {
      await (write.promise as Promise<void>);
      const ff = f as Record<string, string>;
      if (ff.base_url !== undefined) stored = ff.base_url;
      return { ok: true };
    });
    render(<Onboarding onDone={vi.fn()} />);
    await waitFor(() => expect(api.getProviders).toHaveBeenCalled());
    if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

    await screen.findByTestId("ob-provider-openai");
    fireEvent.click(screen.getByTestId("ob-provider-openai"));
    fireEvent.click(screen.getByTestId("ob-endpoint-link"));
    const field = screen.getByTestId("ob-field-base_url");
    api.getProviders.mockRejectedValueOnce(new Error("synthetic-read-unavailable"));
    fireEvent.change(field, { target: { value: "https://a.invalid/v1" } });
    fireEvent.blur(field);
    expect(api.setProvider).toHaveBeenCalledTimes(1);
    fireEvent.change(field, { target: { value: "https://old.invalid/v1" } });
    await act(async () => { write.resolve(undefined); await Promise.resolve(); });
    expect(stored).toBe("https://a.invalid/v1");
    await act(async () => { fireEvent.click(screen.getByTestId("ob-continue")); });
    expect(!!screen.queryByTestId("ob-step-workspace") && stored !== "https://old.invalid/v1").toBe(false);
  });

  it("Next accounts for a sent full-form writer even when every non-secret field equals the old reading", async () => {
    let stored = "api_key";
    let calls = 0;
    const write = deferred();
    const bedrock = (): ProviderInfo => ({
      name: "bedrock",
      title: "AWS Bedrock",
      needs_key: true,
      configured: true,
      values: { auth_method: stored, aws_profile: "default" },
      suggested_models: [],
      recommended_model: null,
      fields: [
        {
          key: "auth_method",
          label: "Connect with",
          secret: false,
          required: false,
          help: "",
          placeholder: "",
          choices: [
            { value: "api_key", label: "Bedrock API key" },
            { value: "profile", label: "AWS profile" },
          ],
        },
        { key: "bedrock_api_key", label: "Bedrock API key", secret: true, required: false, help: "", placeholder: "" },
        { key: "aws_profile", label: "AWS profile", secret: false, required: false, help: "", placeholder: "default" },
      ],
    });
    api.getProviders.mockImplementation(async () => [bedrock()]);
    api.setProvider.mockImplementation(async (_p, f) => {
      if (++calls === 1) await (write.promise as Promise<void>);
      if ((f as Record<string, string>).auth_method !== undefined) stored = (f as Record<string, string>).auth_method;
      return { ok: true };
    });
    render(<Onboarding onDone={vi.fn()} />);
    if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

    await screen.findByTestId("ob-provider-bedrock");
    fireEvent.click(screen.getByTestId("ob-provider-bedrock"));
    fireEvent.click(screen.getByTestId("ob-choice-auth_method-profile"));
    fireEvent.click(screen.getByTestId("ob-test"));
    await waitFor(() => expect(api.setProvider).toHaveBeenCalledTimes(1));
    expect((api.setProvider.mock.calls[0][1] as Record<string, string>).auth_method).toBe("profile");
    fireEvent.click(screen.getByTestId("ob-choice-auth_method-api_key"));
    expect((screen.getByTestId("ob-continue") as HTMLButtonElement).disabled).toBe(false);
    await act(async () => { fireEvent.click(screen.getByTestId("ob-continue")); await Promise.resolve(); });
    const prematureAdvance = !!screen.queryByTestId("ob-step-workspace");
    await act(async () => { write.resolve(undefined); await Promise.resolve(); });
    expect.soft(prematureAdvance).toBe(false);
    expect.soft(!!screen.queryByTestId("ob-step-workspace") && stored !== "api_key").toBe(false);
  });
});

describe("W1-eighth — real Onboarding consumer: overlapping field saves must both persist", () => {
  it.each([false, true])(
    "Next saves both fields when a region blur and an auth-method choice overlap=%s",
    async (overlap) => {
      const stored: Record<string, string> = { region: "us-east-1", auth_method: "api_key", aws_profile: "default" };
      const write = deferred();
      let writes = 0;
      const bedrock = (): ProviderInfo => ({
        name: "bedrock",
        title: "AWS Bedrock",
        needs_key: true,
        configured: true,
        values: { ...stored },
        suggested_models: [],
        recommended_model: null,
        fields: [
          { key: "region", label: "AWS region", secret: false, required: true, help: "", placeholder: "" },
          {
            key: "auth_method",
            label: "Connect with",
            secret: false,
            required: false,
            help: "",
            placeholder: "",
            choices: [
              { value: "api_key", label: "Bedrock API key" },
              { value: "profile", label: "AWS profile" },
            ],
          },
          { key: "bedrock_api_key", label: "Bedrock API key", secret: true, required: false, help: "", placeholder: "" },
          { key: "aws_profile", label: "AWS profile", secret: false, required: false, help: "", placeholder: "default" },
        ],
      });
      api.getProviders.mockImplementation(async () => [bedrock()]);
      api.setProvider.mockImplementation(async (_p, f) => {
        if (++writes === 1) await (write.promise as Promise<void>);
        Object.assign(stored, f);
        return { ok: true };
      });
      render(<Onboarding onDone={vi.fn()} />);
      if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

      await screen.findByTestId("ob-provider-bedrock");
      fireEvent.click(screen.getByTestId("ob-provider-bedrock"));
      const region = screen.getByTestId("ob-field-region");
      fireEvent.change(region, { target: { value: "us-west-2" } });
      fireEvent.blur(region);
      expect(api.setProvider).toHaveBeenCalledTimes(1);
      if (!overlap) await act(async () => { write.resolve(undefined); await Promise.resolve(); });
      fireEvent.click(screen.getByTestId("ob-choice-auth_method-profile"));
      await act(async () => { fireEvent.click(screen.getByTestId("ob-continue")); await Promise.resolve(); });
      await act(async () => { write.resolve(undefined); await Promise.resolve(); });
      expect(stored.region).toBe("us-west-2");
      expect.soft(stored.auth_method).toBe("profile");
      expect.soft(!!screen.queryByTestId("ob-step-workspace")).toBe(true);
      expect(api.verifyProvider).not.toHaveBeenCalled();
    },
  );
});

describe("W1-ninth — real Onboarding consumer: no false Next when the fresh fact meets a stale closure", () => {
  it.each(["settled", "pending"])(
    "Next must not combine a fresh fact flag with an old closure after a full write: %s",
    async (mode) => {
      const stored: Record<string, string> = { region: "us-east-1", auth_method: "api_key", aws_profile: "default" };
      const full = deferred();
      let writes = 0;
      const bedrock = (): ProviderInfo => ({
        name: "bedrock",
        title: "AWS Bedrock",
        needs_key: true,
        configured: true,
        values: { ...stored },
        suggested_models: [],
        recommended_model: null,
        fields: [
          { key: "region", label: "AWS region", secret: false, required: true, help: "", placeholder: "" },
          {
            key: "auth_method",
            label: "Connect with",
            secret: false,
            required: false,
            help: "",
            placeholder: "",
            choices: [
              { value: "api_key", label: "Bedrock API key" },
              { value: "profile", label: "AWS profile" },
            ],
          },
          { key: "bedrock_api_key", label: "Bedrock API key", secret: true, required: false, help: "", placeholder: "" },
          { key: "aws_profile", label: "AWS profile", secret: false, required: false, help: "", placeholder: "default" },
        ],
      });
      api.getProviders.mockImplementation(async () => [bedrock()]);
      api.setProvider.mockImplementation(async (_p, f) => {
        if (++writes === 1) await (full.promise as Promise<void>);
        Object.assign(stored, f);
        return { ok: true };
      });
      render(<Onboarding onDone={vi.fn()} />);
      if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

      await screen.findByTestId("ob-provider-bedrock");
      fireEvent.click(screen.getByTestId("ob-provider-bedrock"));
      fireEvent.click(screen.getByTestId("ob-choice-auth_method-profile"));
      fireEvent.click(screen.getByTestId("ob-test"));
      await waitFor(() => expect(api.setProvider).toHaveBeenCalledTimes(1));
      expect((api.setProvider.mock.calls[0][1] as Record<string, string>).auth_method).toBe("profile");
      if (mode === "settled") await act(async () => { full.resolve(undefined); await Promise.resolve(); });
      const region = screen.getByTestId("ob-field-region");
      fireEvent.change(region, { target: { value: "us-west-2" } });
      fireEvent.blur(region);
      fireEvent.click(screen.getByTestId("ob-choice-auth_method-api_key"));
      await act(async () => { fireEvent.click(screen.getByTestId("ob-continue")); await Promise.resolve(); });
      await act(async () => { full.resolve(undefined); await Promise.resolve(); });
      const advanced = !!screen.queryByTestId("ob-step-workspace");
      const complete = stored.region === "us-west-2" && stored.auth_method === "api_key";
      expect(stored.region).toBe("us-west-2");
      expect(advanced && !complete).toBe(false);
      if (mode === "settled") {
        expect(advanced).toBe(true);
        expect(complete).toBe(true);
      }
    },
  );
});

describe("W1-tenth — real Onboarding consumer: Next owns the whole form revision, not a field save", () => {
  it.each(["before-next-choice", "after-next-choice", "after-next-secret", "after-next-same-field"])(
    "Next must not complete an edited form using only the original list of dirty fields: %s",
    async (mode) => {
      const stored: Record<string, string> = { region: "us-east-1", auth_method: "api_key", aws_profile: "default" };
      const first = deferred();
      let writes = 0;
      const bedrock = (): ProviderInfo => ({
        name: "bedrock",
        title: "AWS Bedrock",
        needs_key: true,
        configured: true,
        values: { region: stored.region, auth_method: stored.auth_method, aws_profile: stored.aws_profile },
        suggested_models: [],
        recommended_model: null,
        fields: [
          { key: "region", label: "AWS region", secret: false, required: true, help: "", placeholder: "" },
          {
            key: "auth_method",
            label: "Connect with",
            secret: false,
            required: false,
            help: "",
            placeholder: "",
            choices: [
              { value: "api_key", label: "Bedrock API key" },
              { value: "profile", label: "AWS profile" },
            ],
          },
          { key: "bedrock_api_key", label: "Bedrock API key", secret: true, required: false, help: "", placeholder: "" },
          { key: "aws_profile", label: "AWS profile", secret: false, required: false, help: "", placeholder: "default" },
        ],
      });
      api.getProviders.mockImplementation(async () => [bedrock()]);
      api.setProvider.mockImplementation(async (_p, f) => {
        if (++writes === 1) await (first.promise as Promise<void>);
        Object.assign(stored, f);
        return { ok: true };
      });
      render(<Onboarding onDone={vi.fn()} />);
      if (screen.queryByTestId("ob-cloud-run")) fireEvent.click(screen.getByTestId("ob-cloud-run"));

      await screen.findByTestId("ob-provider-bedrock");
      fireEvent.click(screen.getByTestId("ob-provider-bedrock"));
      const region = screen.getByTestId("ob-field-region");
      fireEvent.change(region, { target: { value: "us-west-2" } });
      fireEvent.blur(region);
      await waitFor(() => expect(api.setProvider).toHaveBeenCalledTimes(1));
      if (mode === "before-next-choice") fireEvent.click(screen.getByTestId("ob-choice-auth_method-profile"));
      await act(async () => { fireEvent.click(screen.getByTestId("ob-continue")); await Promise.resolve(); });
      expect(screen.queryByTestId("ob-step-workspace")).toBeNull();
      if (mode === "after-next-choice") fireEvent.click(screen.getByTestId("ob-choice-auth_method-profile"));
      if (mode === "after-next-secret") {
        const key = screen.getByTestId("ob-field-bedrock_api_key");
        fireEvent.change(key, { target: { value: "synthetic-new-key" } });
        fireEvent.blur(key);
      }
      if (mode === "after-next-same-field") {
        fireEvent.change(region, { target: { value: "eu-west-1" } });
        fireEvent.blur(region);
      }
      await act(async () => { first.resolve(undefined); await Promise.resolve(); });
      const advanced = !!screen.queryByTestId("ob-step-workspace");
      const desiredRegion = mode === "after-next-same-field" ? "eu-west-1" : "us-west-2";
      const desiredMethod = mode.includes("choice") ? "profile" : "api_key";
      const secretComplete = mode !== "after-next-secret" || stored.bedrock_api_key === "synthetic-new-key";
      const complete = stored.region === desiredRegion && stored.auth_method === desiredMethod && secretComplete;
      expect(advanced && !complete).toBe(false);
      if (mode === "before-next-choice") {
        expect(advanced).toBe(true);
        expect(complete).toBe(true);
      }
      if (!advanced) {
        expect((screen.getByTestId("ob-field-region") as HTMLInputElement).value).toBe(desiredRegion);
        expect(screen.getByTestId(`ob-choice-auth_method-${desiredMethod}`).getAttribute("aria-checked")).toBe("true");
        if (mode === "after-next-secret") {
          expect((screen.getByTestId("ob-field-bedrock_api_key") as HTMLInputElement).value).toBe("synthetic-new-key");
        }
        await act(async () => { fireEvent.click(screen.getByTestId("ob-continue")); await Promise.resolve(); });
        await waitFor(() => expect(screen.queryByTestId("ob-step-workspace")).not.toBeNull());
        expect(stored.region).toBe(desiredRegion);
        expect(stored.auth_method).toBe(desiredMethod);
        if (mode === "after-next-secret") expect(stored.bedrock_api_key === "synthetic-new-key").toBe(true);
      }
    },
  );
});
