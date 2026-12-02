import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import type { DualModelRoutingSettings } from "../api/routingAndLimits";
import { DualModelRoutingCard, type DualModelRoutingApi } from "./DualModelRoutingCard";

initI18n();

function makeMockApi(
  initial: Partial<DualModelRoutingSettings> = {},
  overrides: Partial<DualModelRoutingApi> = {},
): DualModelRoutingApi {
  let state: DualModelRoutingSettings = {
    ok: true,
    enabled: false,
    lead_model: "",
    worker_model: "",
    available_models: ["anthropic:claude-sonnet-4", "anthropic:claude-haiku-3-5", "openai:gpt-4o-mini"],
    model_labels: {
      "anthropic:claude-sonnet-4": "Claude Sonnet 4 · Anthropic",
      "anthropic:claude-haiku-3-5": "Claude Haiku 3.5 · Anthropic",
      "openai:gpt-4o-mini": "GPT-4o mini · OpenAI",
    },
    default_model: "anthropic:claude-sonnet-4",
    ...initial,
  };

  return {
    getRoutingSettings: vi.fn(async () => ({ ...state })),
    updateRoutingSettings: vi.fn(async (patch) => {
      state = { ...state, ...patch, ok: true };
      return { ...state };
    }),
    ...overrides,
  };
}

describe("DualModelRoutingCard", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage("zh");
  });

  afterEach(() => {
    cleanup();
  });

  it("renders a section heading under Models, loads routing settings, and toggles dual-model mode", async () => {
    const api = makeMockApi();
    const onChange = vi.fn();

    render(<DualModelRoutingCard api={api} onChange={onChange} />);

    const heading = await screen.findByRole("heading", { level: 2, name: "双模型省钱模式" });
    expect(heading).toBeTruthy();
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();

    const toggle = await screen.findByRole("switch");
    expect(toggle.getAttribute("aria-checked")).toBe("false");

    fireEvent.click(toggle);

    await waitFor(() => expect(toggle.getAttribute("aria-checked")).toBe("true"));
    expect(api.updateRoutingSettings).toHaveBeenCalledWith({
      enabled: true,
      lead_model: "",
      worker_model: "",
    });
    expect(onChange).toHaveBeenCalledTimes(1);
    // Warns honestly when enabled without a Worker model selected
    expect(screen.getByTestId("dual-routing-missing-worker")).toBeTruthy();
  });

  it("updates Lead and Worker models and warns if Lead equals Worker", async () => {
    const api = makeMockApi({ enabled: true, lead_model: "anthropic:claude-sonnet-4", worker_model: "" });

    render(<DualModelRoutingCard api={api} />);

    const workerSelect = (await screen.findByTestId("dual-routing-worker-select")) as HTMLSelectElement;
    fireEvent.change(workerSelect, { target: { value: "anthropic:claude-sonnet-4" } });

    await waitFor(() => expect(screen.getByTestId("dual-routing-same-model")).toBeTruthy());

    fireEvent.change(workerSelect, { target: { value: "anthropic:claude-haiku-3-5" } });
    await waitFor(() => expect(screen.queryByTestId("dual-routing-same-model")).toBeNull());
    expect(api.updateRoutingSettings).toHaveBeenLastCalledWith({
      enabled: true,
      lead_model: "anthropic:claude-sonnet-4",
      worker_model: "anthropic:claude-haiku-3-5",
    });
    expect(screen.getByTestId("dual-routing-saved")).toBeTruthy();
  });

  it("retains last confirmed state and displays error when save fails", async () => {
    const api = makeMockApi(
      { enabled: false },
      {
        updateRoutingSettings: vi.fn(async () => ({
          ok: false,
          enabled: false,
          lead_model: "",
          worker_model: "",
          error: "写入配置受阻",
        })),
      },
    );

    render(<DualModelRoutingCard api={api} />);

    const toggle = await screen.findByRole("switch");
    fireEvent.click(toggle);

    const alert = await screen.findByTestId("dual-routing-save-error");
    expect(alert.textContent).toContain("写入配置受阻");
    expect(toggle.getAttribute("aria-checked")).toBe("false");
  });
});
