// KdnaRailSection — the side panel's 判断 view: the session's active judgment.
// Honesty contract under test: empty state offers doorways (no fake active),
// the active card states INJECTION facts only (worksBy), the boundary line is
// the protocol fact (single-asset default, Cluster = explicit capability),
// and the live pulse fires on turn events while an asset is active.
//
// Since D6 rev (2026-09-16) the activation FACT is fetched once by the app (it also feeds the
// session-header chip), so the component renders the `load` it is handed. These cases therefore
// feed the state directly — the fetch itself is covered by useKdnaFact.test.ts.
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { KdnaRailSection } from "./KdnaRailSection";
import { initI18n } from "../i18n";

initI18n();

vi.mock("../api", () => ({
  getSettings: vi.fn(),
}));

import { getSettings } from "../api";

const settingsMock = getSettings as ReturnType<typeof vi.fn>;

const SETTINGS = {
  kdna_injection: {
    policy: "by-model-tier",
    small_tier: { rendering: "compact", models: ["ollama:qwen3.5:4b"] },
    cloud_tier: { rendering: "full" },
    current_model: "gpt-x",
  },
};

const RECORD = {
  path: "/ws/x.kdna",
  name: "代码评审私规",
  asset_id: "kdna:pack:code-review",
  version: "0.2.0",
  digest: null,
  profile: "default",
  state: "active" as const,
  activated_at: "2026-08-07",
  plan_summary: {},
  capsule_summary: {},
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const renderSection = (props: Partial<Parameters<typeof KdnaRailSection>[0]> = {}) =>
  render(
    <KdnaRailSection
      load={{ state: "ready", record: null }}
      model="ollama:qwen3.5:4b"
      turnNonce={0}
      onOpenPacks={() => {}}
      onCreate={() => {}}
      {...props}
    />,
  );

describe("KdnaRailSection", () => {
  it("empty state: honest not-connected + two doorways", async () => {
    settingsMock.mockResolvedValue(SETTINGS);
    renderSection();
    await screen.findByTestId("rail-kdna-empty");
    expect(screen.getByTestId("rail-kdna-summary").textContent).toContain("未连接");
    expect(screen.getByTestId("rail-kdna-pick")).toBeTruthy();
    expect(screen.getByTestId("rail-kdna-create")).toBeTruthy();
  });

  it("active: injection facts only (worksBy), no per-axiom follow claims", async () => {
    settingsMock.mockResolvedValue(SETTINGS);
    renderSection({ load: { state: "ready", record: RECORD } });
    await screen.findByTestId("rail-kdna-active");
    const worksBy = screen.getByTestId("rail-kdna-worksby").textContent || "";
    expect(worksBy).toContain("本任务正按《代码评审私规》的判断交付");
    expect(worksBy).toContain("compact");
    // the honesty line: states injection, never "followed these axioms"
    expect(worksBy).not.toMatch(/遵循|遵守/);
    expect(screen.getByTestId("rail-kdna-summary").textContent).toContain("支持本任务");
  });

  it("boundary line states the protocol fact (no 'not enabled' wording)", async () => {
    settingsMock.mockResolvedValue(SETTINGS);
    const { container } = renderSection({ load: { state: "ready", record: RECORD } });
    await screen.findByTestId("rail-kdna-active");
    const text = container.textContent || "";
    expect(text).toContain("单资产是默认路径");
    expect(text).toContain("Cluster 为协议定义的高级能力");
    expect(text).not.toContain("未启用");
  });

  it("turn event while active fires the injected-this-turn pulse", async () => {
    settingsMock.mockResolvedValue(SETTINGS);
    const { rerender } = render(
      <KdnaRailSection load={{ state: "ready", record: RECORD }} model="m" turnNonce={0} />,
    );
    await screen.findByTestId("rail-kdna-active");
    expect(screen.queryByTestId("rail-kdna-pulse")).toBeNull();
    rerender(<KdnaRailSection load={{ state: "ready", record: RECORD }} model="m" turnNonce={1} />);
    await screen.findByTestId("rail-kdna-pulse");
  });

  it("per-turn honesty: no pulse when backend says nothing injected this turn", async () => {
    // A ledger-active asset (RECORD) + a turn — BUT the backend's per-turn kdna
    // payload says nothing was injected (e.g. activated after the engine was built).
    // The pulse must NOT claim "injected this turn".
    settingsMock.mockResolvedValue(SETTINGS);
    const { rerender } = render(
      <KdnaRailSection load={{ state: "ready", record: RECORD }} model="m" turnNonce={0} turnKdna={null} kdnaPerTurnKnown />,
    );
    await screen.findByTestId("rail-kdna-active");
    expect(screen.queryByTestId("rail-kdna-pulse")).toBeNull();
    rerender(
      <KdnaRailSection load={{ state: "ready", record: RECORD }} model="m" turnNonce={1} turnKdna={null} kdnaPerTurnKnown />,
    );
    expect(screen.queryByTestId("rail-kdna-pulse")).toBeNull();
  });

  it("per-turn honesty: pulse fires only when the turn actually carried the judgment", async () => {
    settingsMock.mockResolvedValue(SETTINGS);
    const { rerender } = render(
      <KdnaRailSection load={{ state: "ready", record: RECORD }} model="m" turnNonce={0} turnKdna={null} kdnaPerTurnKnown />,
    );
    await screen.findByTestId("rail-kdna-active");
    expect(screen.queryByTestId("rail-kdna-pulse")).toBeNull();
    rerender(
      <KdnaRailSection load={{ state: "ready", record: RECORD }} model="m" turnNonce={1} turnKdna={{ title: "代码评审私规" }} kdnaPerTurnKnown />,
    );
    await screen.findByTestId("rail-kdna-pulse");
  });

  it("a failed read renders an honest error whose retry is reported upward", async () => {
    settingsMock.mockResolvedValue(SETTINGS);
    const onRetry = vi.fn();
    renderSection({ load: { state: "error", record: null }, onRetry });
    await screen.findByTestId("rail-kdna-error");
    fireEvent.click(screen.getByTestId("rail-kdna-error-retry"));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});
