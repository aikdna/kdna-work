// Injection-switch task: the Settings ▸ Models surface must make the capsule
// rendering selection visible — policy by model tier, the small tier's measured
// models, and what the current default model actually gets.
import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { KdnaInjectionCard } from "./ManageTabs";
import type { ModelSettings } from "../api";
import { initI18n } from "../i18n";

// Real translations (zh default) so t() interpolates {{model}}/{{rendering}}.
initI18n();

function settingsWith(inj: ModelSettings["kdna_injection"]): ModelSettings {
  return {
    provider: "openai",
    model: "anthropic:claude-opus-4-8",
    models: [],
    has_key: true,
    model_ready: true,
    source: "store",
    onboarded: true,
    surfaces: { cowork: true, chat: false, code: true },
    scratch_base: "~/kdna-work",
    secrets_path: "/state/secrets.json",
    kdna_injection: inj,
  } as ModelSettings;
}

afterEach(cleanup);

describe("KdnaInjectionCard (settings visibility of the rendering selection)", () => {
  it("renders the tier policy, the measured small-tier models and the current rendering", () => {
    render(
      <KdnaInjectionCard
        settings={settingsWith({
          policy: "by-model-tier",
          small_tier: { rendering: "compact", models: ["qwen3.5:4b", "llama3.2:3b"] },
          cloud_tier: { rendering: "full" },
          current_model: "ollama:qwen3.5:4b",
          current_rendering: "compact",
        })}
      />,
    );
    const card = screen.getByTestId("kdna-injection-card");
    // the measured recommendation list is shown verbatim
    expect(card.textContent).toContain("qwen3.5:4b · llama3.2:3b");
    // current default → its rendering
    const current = screen.getByTestId("kdna-injection-current");
    expect(current.textContent).toContain("ollama:qwen3.5:4b");
    expect(current.textContent).toContain("compact");
  });

  it("shows full rendering for a cloud default model", () => {
    render(
      <KdnaInjectionCard
        settings={settingsWith({
          policy: "by-model-tier",
          small_tier: { rendering: "compact", models: ["qwen3.5:4b", "llama3.2:3b"] },
          cloud_tier: { rendering: "full" },
          current_model: "anthropic:claude-opus-4-8",
          current_rendering: "full",
        })}
      />,
    );
    expect(screen.getByTestId("kdna-injection-current").textContent).toContain("full");
  });

  it("hides quietly on an older backend without the field", () => {
    const { container } = render(<KdnaInjectionCard settings={settingsWith(undefined)} />);
    expect(container.innerHTML).toBe("");
  });
});
