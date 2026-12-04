import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n, setLanguage } from "./i18n";
import { displaySessionTitle } from "./humanize";
import { sanitizeProviderError } from "./providers/errorSanitize";
import { fetchProviderModels, type ProviderInfo } from "./api";
import { Composer } from "./components/Composer";
import { ProviderForm, useProviderSetup } from "./providers/ProviderSetup";
import { ModelsTab } from "./components/ManageTabs";
import { SettingsView } from "./components/SettingsView";
import { Onboarding } from "./components/Onboarding";

initI18n();

const OPENAI_UNCONFIGURED: ProviderInfo = {
  name: "openai",
  title: "OpenAI",
  needs_key: true,
  configured: false,
  values: {},
  suggested_models: ["gpt-5.4", "gpt-5.4-mini"],
  recommended_model: "gpt-5.4",
  fields: [
    { key: "api_key", label: "API Key", secret: true, required: true, help: "", placeholder: "sk-…" },
    { key: "base_url", label: "Endpoint", secret: false, required: false, help: "", placeholder: "" },
  ],
};

function ProviderFormHarness({
  provider,
  onSaved,
}: {
  provider: ProviderInfo;
  onSaved?: () => void;
}) {
  const ps = useProviderSetup({ onSaved });
  const opened = ps.sel === provider.name;
  return (
    <div>
      {!opened && (
        <button data-testid="open-provider" onClick={() => ps.openProvider(provider.name)}>
          Open
        </button>
      )}
      {opened && <ProviderForm ps={ps} tp="sec" />}
    </div>
  );
}

beforeEach(async () => {
  localStorage.clear();
  await setLanguage("zh");
});

afterEach(async () => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  await setLanguage("zh");
});

describe("Wave 3 — i18n zero-leak & session title normalization", () => {
  it("normalizes empty and raw 'New session' titles into localized untitled text", async () => {
    await setLanguage("zh");
    expect(displaySessionTitle("", i18n.t)).toBe("新会话");
    expect(displaySessionTitle("   ", i18n.t)).toBe("新会话");
    expect(displaySessionTitle("New session", i18n.t)).toBe("新会话");
    expect(displaySessionTitle("new session", i18n.t)).toBe("新会话");
    expect(displaySessionTitle("新会话", i18n.t)).toBe("新会话");
    expect(displaySessionTitle("Q3 复盘", i18n.t)).toBe("Q3 复盘");

    await setLanguage("en");
    expect(displaySessionTitle("", i18n.t)).toBe("New session");
    expect(displaySessionTitle("New session", i18n.t)).toBe("New session");
    expect(displaySessionTitle("Quarterly Review", i18n.t)).toBe("Quarterly Review");
  });

  it("renders Composer UsageDetails 100% localized in Chinese with zero English leaks", async () => {
    await setLanguage("zh");
    render(
      <Composer
        connected
        running={false}
        sessionId="sess-usage-1"
        workspace="/tmp/demo-space"
        model="custom:my-model"
        models={["custom:my-model"]}
        modelLabels={{}}
        contextBar
        modeReady
        mode="standard"
        usage={{
          context: 1800,
          byModel: {
            "custom:my-model": {
              input: 1200,
              output: 400,
              cache_read: 800,
              cache_write: 200,
            },
          },
        }}
        onSend={vi.fn()}
        onInterrupt={vi.fn()}
        onModeChange={vi.fn()}
        onModelChange={vi.fn()}
      />,
    );

    const chip = screen.getByTestId("usage-chip");
    fireEvent.click(chip);
    const popover = await screen.findByTestId("usage-popover");
    const text = popover.textContent || "";

    expect(text).toContain(i18n.t("composer.sessionTotalsHeading"));
    expect(text).toContain(i18n.t("composer.uncachedInput"));
    expect(text).toContain(i18n.t("composer.cacheReads"));
    expect(text).toContain(i18n.t("composer.cacheWrites"));
    expect(text).toContain(i18n.t("composer.totalInput"));
    expect(text).toContain(i18n.t("composer.plainOutput"));
    expect(text).toContain(i18n.t("composer.customModelNoMeter"));

    for (const leaked of [
      "Context window",
      "Session totals",
      "Uncached input",
      "Cache reads",
      "Cache writes",
      "Total input",
      "Context meter unavailable for custom models.",
    ]) {
      expect(text).not.toContain(leaked);
    }
  });

  it("suppresses transient permission checking banner when modeStatusVisible is false", async () => {
    vi.useFakeTimers();
    try {
      render(
        <Composer
          connected
          running={false}
          sessionId="sess-switch-1"
          workspace="/tmp/demo-space"
          model="openai:gpt-5.4"
          models={["openai:gpt-5.4"]}
          modeReady={false}
          modeStatusVisible={false}
          mode="standard"
          onSend={vi.fn()}
          onInterrupt={vi.fn()}
          onModeChange={vi.fn()}
          onModelChange={vi.fn()}
        />,
      );
      await act(async () => {
        vi.advanceTimersByTime(3000);
      });
      expect(screen.queryByTestId("permission-mode-status")).toBeNull();
      expect(screen.queryByText(i18n.t("composer.modeChecking"))).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not flash permission checking on normal handshake (<2.5s) and never renders reconnect button without modeError", async () => {
    vi.useFakeTimers();
    try {
      const onModeReconnect = vi.fn();
      const { rerender } = render(
        <Composer
          connected
          running={false}
          sessionId="sess-normal-1"
          workspace="/tmp/demo-space"
          model="openai:gpt-5.4"
          models={["openai:gpt-5.4"]}
          modeReady={false}
          modeStatusVisible
          onModeReconnect={onModeReconnect}
          mode="interactive"
          onSend={vi.fn()}
          onInterrupt={vi.fn()}
          onModeChange={vi.fn()}
          onModelChange={vi.fn()}
        />,
      );
      // Normal session open latency (< 2.5s) stays silent — no checking banner or reconnect button.
      await act(async () => {
        vi.advanceTimersByTime(1500);
      });
      expect(screen.queryByTestId("permission-mode-status")).toBeNull();

      // Even if a handshake genuinely stalls past 2.5s without an error, never show a misleading Reconnect button.
      await act(async () => {
        vi.advanceTimersByTime(1500);
      });
      const status = screen.getByTestId("permission-mode-status");
      expect(status.textContent).toContain(i18n.t("composer.modeChecking"));
      expect(screen.queryByRole("button", { name: i18n.t("composer.modeReconnect") })).toBeNull();

      // Genuine modeError DOES surface the Reconnect action.
      rerender(
        <Composer
          connected={false}
          running={false}
          sessionId="sess-normal-1"
          workspace="/tmp/demo-space"
          model="openai:gpt-5.4"
          models={["openai:gpt-5.4"]}
          modeReady={false}
          modeStatusVisible
          modeError={i18n.t("composer.modeDisconnected")}
          onModeReconnect={onModeReconnect}
          mode="interactive"
          onSend={vi.fn()}
          onInterrupt={vi.fn()}
          onModeChange={vi.fn()}
          onModelChange={vi.fn()}
        />,
      );
      expect(screen.getByRole("button", { name: i18n.t("composer.modeReconnect") })).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("Wave 3 — provider error sanitization & live model discovery", () => {
  it("strips API keys, bearer tokens, and raw upstream JSON bodies without echoing secrets", async () => {
    await setLanguage("zh");
    const syntheticKey = ["sk", "synthetic", "1234567890abcdef"].join("-");
    const rawAuth = `{"error":{"message":"Incorrect API key provided: ${syntheticKey}","type":"invalid_request_error","code":"invalid_api_key"}}`;
    const cleanAuth = sanitizeProviderError(rawAuth);
    expect(cleanAuth).toBe(i18n.t("api.providerAuthFailed"));
    expect(cleanAuth).not.toContain(syntheticKey);
    expect(cleanAuth).not.toContain("{");

    const rawRate = '{"error":{"code":429,"message":"Rate limit exceeded for org"}}';
    expect(sanitizeProviderError(rawRate)).toBe(i18n.t("api.providerRateLimited"));

    const rawHtml = "<!doctype html><html><body>502 Bad Gateway</body></html>";
    expect(sanitizeProviderError(rawHtml)).toBe(i18n.t("api.providerEndpointError"));

    // Short, safe, user-facing messages remain readable.
    expect(sanitizeProviderError("missing: API key")).toBe("missing: API key");
  });

  it("fetchProviderModels hits /v1/providers/{provider}/models?refresh=1 and falls back cleanly offline", async () => {
    const fetchMock = vi.fn(async (url: string) => {
      if (String(url).includes("/v1/providers/openai/models?refresh=1")) {
        return {
          ok: true,
          json: async () => ({
            ok: true,
            provider: "openai",
            source: "live",
            models: [
              { id: "gpt-5.4", label: "GPT-5.4", context_window: 200000, reasoning: true },
              { id: "gpt-5.4-mini", label: "GPT-5.4 Mini" },
            ],
          }),
        };
      }
      throw new Error("network down");
    });
    vi.stubGlobal("fetch", fetchMock);

    const live = await fetchProviderModels("openai", true);
    expect(live.ok).toBe(true);
    expect(live.source).toBe("live");
    expect(live.models).toHaveLength(2);
    expect(live.models[0]).toEqual({
      id: "gpt-5.4",
      label: "GPT-5.4",
      context_window: 200000,
      reasoning: true,
    });

    const offline = await fetchProviderModels("anthropic", true);
    expect(offline.ok).toBe(false);
    expect(offline.source).toBe("fallback");
    expect(offline.models).toEqual([]);
  });

  it("ModelsTab refreshes live models and shows live/fallback source badge", async () => {
    const configuredOpenAi: ProviderInfo = { ...OPENAI_UNCONFIGURED, configured: true };
    let refreshCount = 0;
    const fetchMock = vi.fn(async (url: string) => {
      const s = String(url);
      if (s.includes("/v1/settings")) {
        return {
          ok: true,
          json: async () => ({
            model: "openai:gpt-5.4",
            models: ["openai:gpt-5.4"],
            model_labels: { "openai:gpt-5.4": "GPT-5.4" },
          }),
        };
      }
      if (s.includes("/v1/providers/openai/models")) {
        refreshCount += 1;
        if (s.includes("refresh=1")) {
          return {
            ok: true,
            json: async () => ({
              ok: true,
              provider: "openai",
              source: "live",
              models: [
                { id: "gpt-5.4", label: "GPT-5.4", context_window: 200000, reasoning: true },
                { id: "gpt-5.4-pro", label: "GPT-5.4 Pro", context_window: 256000, reasoning: true },
              ],
            }),
          };
        }
        return {
          ok: true,
          json: async () => ({
            ok: true,
            provider: "openai",
            source: "fallback",
            models: [{ id: "gpt-5.4", label: "GPT-5.4" }],
          }),
        };
      }
      if (s.includes("/v1/providers")) {
        return { ok: true, json: async () => [configuredOpenAi] };
      }
      return { ok: true, json: async () => ({}) };
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<ModelsTab />);
    const card = await screen.findByTestId("set-provider-openai");
    fireEvent.click(card);

    const badge = await screen.findByTestId("models-source-badge");
    expect(badge.textContent).toBe(i18n.t("models.sourceFallback"));

    fireEvent.click(screen.getByTestId("models-refresh-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("models-source-badge").textContent).toBe(
        i18n.t("models.sourceLive"),
      );
    });
    expect(refreshCount).toBeGreaterThanOrEqual(2);
    expect(await screen.findByText("GPT-5.4 Pro")).toBeTruthy();
  });
});

describe("Wave 3 — secure API key UX (visible paste -> verify/skip -> permanent mask)", () => {
  it("supports visible initial paste, skip-verify save, and permanent masked state with zero plaintext readback", async () => {
    let saved = false;
    const verifyCalls: unknown[] = [];
    const setCalls: unknown[] = [];
    const synthKey = ["sk", "demo", "visible", "paste", "99"].join("-");

    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const s = String(url);
      if (s.endsWith("/v1/providers") && (!init?.method || init.method === "GET")) {
        return {
          ok: true,
          json: async () => [{ ...OPENAI_UNCONFIGURED, configured: saved }],
        };
      }
      if (s.includes("/v1/providers/openai/verify")) {
        verifyCalls.push(init?.body);
        return { ok: true, json: async () => ({ ok: true }) };
      }
      if (s.endsWith("/v1/providers") && init?.method === "POST") {
        setCalls.push(init.body);
        saved = true;
        return { ok: true, json: async () => ({ ok: true }) };
      }
      return { ok: true, json: async () => ({ ok: true }) };
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<ProviderFormHarness provider={OPENAI_UNCONFIGURED} />);
    fireEvent.click(screen.getByTestId("open-provider"));

    // Initial paste is visible (type="text") with an explicit show/hide toggle.
    const input = (await screen.findByTestId("sec-field-api_key")) as HTMLInputElement;
    expect(input.type).toBe("text");
    fireEvent.click(screen.getByTestId("sec-toggle-visibility-api_key"));
    expect((screen.getByTestId("sec-field-api_key") as HTMLInputElement).type).toBe("password");
    fireEvent.click(screen.getByTestId("sec-toggle-visibility-api_key"));
    expect((screen.getByTestId("sec-field-api_key") as HTMLInputElement).type).toBe("text");

    fireEvent.change(input, { target: { value: synthKey } });

    // Explicit save-without-verifying persists key without calling verifyProvider.
    fireEvent.click(screen.getByTestId("sec-save-unverified"));
    await waitFor(() => expect(setCalls.length).toBe(1));
    expect(verifyCalls.length).toBe(0);

    // Once saved, secret is permanently masked with zero plaintext readback.
    const masked = await screen.findByTestId("sec-masked-api_key");
    expect(masked.textContent).toContain("••••••••••••");
    expect(masked.textContent).not.toContain(synthKey);
    expect(screen.queryByTestId("sec-field-api_key")).toBeNull();
    expect(screen.getByTestId("sec-replace-api_key")).toBeTruthy();

    // Clicking Replace opens a fresh EMPTY input (never reveals previously saved key).
    fireEvent.click(screen.getByTestId("sec-replace-api_key"));
    const replacementInput = (await screen.findByTestId("sec-field-api_key")) as HTMLInputElement;
    expect(replacementInput.value).toBe("");
    expect(replacementInput.type).toBe("text");
  });
});

describe("Wave 3 — multilingual offline Whisper voice settings", () => {
  it("defaults to multilingual ggml-base.bin + auto language and wires Tauri model/language commands", async () => {
    let voiceStatus = {
      recording: false,
      owner: null as string | null,
      phase: "idle",
      supported: true,
      model_verified: true,
      model_installed: true,
      test_passed: true,
      model_id: "ggml-base.bin",
      model_name: "ggml-base.bin",
      model_bytes: 147_951_465,
      language: "auto",
      multilingual: true,
      available_models: [
        {
          id: "ggml-base.bin",
          label: "Whisper Base (Multilingual)",
          approx_bytes: 147_951_465,
          multilingual: true,
          installed: true,
          active: true,
        },
        {
          id: "ggml-small.bin",
          label: "Whisper Small (Multilingual)",
          approx_bytes: 487_601_967,
          multilingual: true,
          installed: false,
          active: false,
        },
        {
          id: "ggml-large-v3-turbo.bin",
          label: "Whisper Large Turbo (Multilingual)",
          approx_bytes: 1_624_555_275,
          multilingual: true,
          installed: false,
          active: false,
        },
        {
          id: "ggml-base.en.bin",
          label: "Whisper Base (English only)",
          approx_bytes: 147_964_211,
          multilingual: false,
          installed: false,
          active: false,
        },
      ],
      download_in_progress: false,
      device_summary: "local",
      compatibility_reason: null,
    };

    const invoke = vi.fn(async (cmd: string, args?: Record<string, unknown>) => {
      if (cmd === "get_dictation_status") return voiceStatus;
      if (cmd === "set_dictation_model" && args?.modelId) {
        const modelId = String(args.modelId);
        voiceStatus = {
          ...voiceStatus,
          model_id: modelId,
          model_name: modelId,
          multilingual: modelId !== "ggml-base.en.bin",
          available_models: voiceStatus.available_models.map((m) => ({
            ...m,
            active: m.id === modelId,
          })),
        };
        return voiceStatus;
      }
      if (cmd === "set_dictation_language" && args?.language) {
        voiceStatus = { ...voiceStatus, language: String(args.language) };
        return voiceStatus;
      }
      return null;
    });
    vi.stubGlobal("__TAURI__", { core: { invoke }, event: { listen: async () => () => {} } });
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({}) })));

    render(<SettingsView initialTab="voice" />);
    const selector = (await screen.findByTestId("voice-model-selector")) as HTMLSelectElement;
    expect(selector.value).toBe("ggml-base.bin");
    expect(screen.getByTestId("voice-active-model-title").textContent).not.toContain(
      "Whisper Base · English",
    );
    expect(screen.queryByTestId("voice-en-only-warning")).toBeNull();

    // Switch to Whisper Small (multilingual)
    fireEvent.change(selector, { target: { value: "ggml-small.bin" } });
    await waitFor(() =>
      expect(invoke).toHaveBeenCalledWith("set_dictation_model", { modelId: "ggml-small.bin" }),
    );

    // Switch to English-only model -> shows explicit English-only warning
    fireEvent.change(selector, { target: { value: "ggml-base.en.bin" } });
    await waitFor(() =>
      expect(invoke).toHaveBeenCalledWith("set_dictation_model", { modelId: "ggml-base.en.bin" }),
    );
    expect(await screen.findByTestId("voice-en-only-warning")).toBeTruthy();

    // Switch recognition language to zh
    fireEvent.click(screen.getByTestId("voice-lang-zh"));
    await waitFor(() =>
      expect(invoke).toHaveBeenCalledWith("set_dictation_language", { language: "zh" }),
    );
  });
});

describe("Wave 3 — seamless single-mount 3-step first-run Onboarding", () => {
  it("transitions continuously from Step 0 (naming) to Step 1 (model) without unmounting or splash", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (String(url).includes("/v1/providers")) {
          return { ok: true, json: async () => [OPENAI_UNCONFIGURED] };
        }
        return { ok: true, json: async () => ({ ok: true }) };
      }),
    );

    const onSaveAssistantName = vi.fn(async (name: string) => ({ id: "sa-wave3", name }));
    const { container } = render(
      <Onboarding
        needsName
        onSaveAssistantName={onSaveAssistantName}
        onDone={vi.fn()}
      />,
    );

    const rootNode = await screen.findByTestId("onboarding");
    expect(screen.getByTestId("ob-step-name")).toBeTruthy();
    expect(container.querySelector(".boot-splash")).toBeNull();

    fireEvent.change(screen.getByTestId("ob-name-input"), { target: { value: "小雅" } });
    fireEvent.click(screen.getByTestId("ob-name-submit"));

    await screen.findByTestId("ob-step-model");
    expect(onSaveAssistantName).toHaveBeenCalledWith("小雅");
    // Same DOM node stays mounted across Step 0 -> Step 1: zero splash interruption!
    expect(screen.getByTestId("onboarding")).toBe(rootNode);
    expect(container.querySelector(".boot-splash")).toBeNull();
  });
});
