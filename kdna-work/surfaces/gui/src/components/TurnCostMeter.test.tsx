import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import i18n, { initI18n } from "../i18n";
import type { SessionUsage } from "../types";
import { TurnCostMeter } from "./TurnCostMeter";

initI18n();

const SAMPLE_USAGE: SessionUsage = {
  byModel: {
    "anthropic:claude-sonnet-4": {
      model: "anthropic:claude-sonnet-4",
      input: 8000,
      output: 2400,
      cache_read: 2000,
      cache_write: 0,
    },
  },
  context: 40000,
};

describe("TurnCostMeter", () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    await i18n.changeLanguage("zh");
  });

  afterEach(() => {
    cleanup();
  });

  it("returns null with zero placeholder when idle or when usage is empty", () => {
    const emptyUsage: SessionUsage = { byModel: {}, context: 0 };
    const r1 = render(<TurnCostMeter usage={emptyUsage} />);
    expect(r1.container.firstChild).toBeNull();
    cleanup();

    const r2 = render(
      <TurnCostMeter
        usage={SAMPLE_USAGE}
        idle={true}
        costKnown={true}
        turnCostUsd={0.02}
        sessionCostUsd={0.12}
      />,
    );
    expect(r2.container.firstChild).toBeNull();
  });

  it("displays USD cost, context percentage, and Lead/Worker savings when costKnown is true", () => {
    render(
      <TurnCostMeter
        usage={SAMPLE_USAGE}
        contextWindow={200000}
        costKnown={true}
        turnCostUsd={0.014}
        sessionCostUsd={0.28}
        routingStats={{
          lead_calls: 2,
          worker_calls: 4,
          estimated_savings_usd: 0.045,
        }}
      />,
    );

    expect(screen.getByTestId("turn-cost-meter")).toBeTruthy();
    expect(screen.getByTestId("turn-cost-meter-headline").textContent).toContain("$0.014");
    expect(screen.getByTestId("turn-cost-meter-headline").textContent).toContain("$0.28");
    expect(screen.getByTestId("turn-cost-meter-context").textContent).toContain("20%");
    expect(screen.getByTestId("turn-cost-meter-savings").textContent).toContain("$0.045");
  });

  it("shows tokens only and NEVER fabricates $0.00 when costKnown is false (e.g. Ollama)", () => {
    const { container } = render(
      <TurnCostMeter
        usage={SAMPLE_USAGE}
        contextWindow={100000}
        costKnown={false}
        turnCostUsd={0}
        sessionCostUsd={0}
        routingStats={{ lead_calls: 1, worker_calls: 2, estimated_savings_usd: 0 }}
      />,
    );

    const headline = screen.getByTestId("turn-cost-meter-headline").textContent || "";
    expect(headline).toContain("12.4k tokens");
    expect(container.textContent || "").not.toContain("$");
    expect(screen.getByTestId("turn-cost-meter-savings").textContent).toContain("2 步");

    // Open popover and confirm unknown-price explanation is shown honestly
    fireEvent.click(screen.getByTestId("turn-cost-meter-trigger"));
    expect(screen.getByTestId("turn-cost-unknown-price-note")).toBeTruthy();
  });

  it("opens limit popover and calls onUpdateLimits with updated per-turn and session USD caps", async () => {
    const onUpdateLimits = vi.fn(async () => {});
    render(
      <TurnCostMeter
        usage={SAMPLE_USAGE}
        contextWindow={200000}
        costKnown={true}
        turnCostUsd={0.05}
        sessionCostUsd={0.25}
        turnCostLimitUsd={1.0}
        sessionCostLimitUsd={5.0}
        onUpdateLimits={onUpdateLimits}
      />,
    );

    fireEvent.click(screen.getByTestId("turn-cost-meter-trigger"));
    expect(screen.getByTestId("turn-cost-popover")).toBeTruthy();

    const turnInput = screen.getByTestId("turn-cost-limit-turn-input") as HTMLInputElement;
    const sessionInput = screen.getByTestId("turn-cost-limit-session-input") as HTMLInputElement;
    expect(turnInput.value).toBe("1");
    expect(sessionInput.value).toBe("5");

    fireEvent.change(turnInput, { target: { value: "0.75" } });
    fireEvent.change(sessionInput, { target: { value: "3.5" } });
    fireEvent.click(screen.getByTestId("turn-cost-limit-save"));

    await waitFor(() =>
      expect(onUpdateLimits).toHaveBeenCalledWith({
        max_cost_usd: 0.75,
        session_cost_limit_usd: 3.5,
      }),
    );
    expect(await screen.findByTestId("turn-cost-limit-saved")).toBeTruthy();
  });
});
