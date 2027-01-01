// KdnaRailSection — Active Context panel (Memory + Domain Judgment Assets).
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { KdnaRailSection } from "./KdnaRailSection";
import { initI18n } from "../i18n";

initI18n();

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.useRealTimers();
});

const renderSection = (props: Partial<Parameters<typeof KdnaRailSection>[0]> = {}) =>
  render(
    <KdnaRailSection
      turnNonce={0}
      onOpenPacks={() => {}}
      onCreate={() => {}}
      {...props}
    />,
  );

describe("KdnaRailSection (Active Context panel)", () => {
  it("renders Memory and Domain Asset layers with honest idle defaults and zero Soul layer", () => {
    renderSection();
    expect(screen.getByTestId("active-context-panel")).toBeTruthy();
    expect(screen.queryByTestId("active-context-soul")).toBeNull();
    expect(screen.getByTestId("active-context-memory-status").textContent).toContain("标准对话");
    expect(screen.getByTestId("active-context-domain-status").textContent).toContain("自动匹配");
    expect(screen.getByTestId("rail-kdna-pick")).toBeTruthy();
    expect(screen.getByTestId("rail-kdna-create")).toBeTruthy();
  });

  it("displays live Memory count and clickable multi-asset ReadTrace entries", () => {
    const onOpenCitation = vi.fn();
    renderSection({
      personalContextTrace: {
        memory_count: 3,
        memory_ids: ["m1", "m2", "m3"],
        ephemeral: false,
      },
      readTrace: {
        mode: "custom",
        assets: [
          {
            asset_id: "kdna:official:code-review",
            asset_version: "1.0.0",
            file_sha256: "sha256:abc",
            title: "代码评审系统",
            read_judgment_ids: ["j1", "j2"],
            cited_judgment_ids: ["j1"],
            unverified_citation_count: 0,
            truncated_total: 0,
          },
        ],
      },
      onOpenCitation,
    });
    expect(screen.getByTestId("active-context-memory-status").textContent).toContain("3");
    const assetBtn = screen.getByTestId("active-context-asset");
    expect(assetBtn.textContent).toContain("代码评审系统");
    fireEvent.click(assetBtn);
    expect(onOpenCitation).toHaveBeenCalledWith({
      assetId: "kdna:official:code-review",
      version: "1.0.0",
      judgmentId: "j1",
      title: "代码评审系统",
    });
  });

  it("shows Ephemeral zero-memory status and pure LLM mode when toggled", () => {
    renderSection({
      ephemeral: true,
      workJudgment: {
        mode: "none",
      },
    });
    expect(screen.getByTestId("active-context-ephemeral")).toBeTruthy();
    expect(screen.getByTestId("active-context-memory-status").textContent).toContain("零记忆读写");
    expect(screen.getByTestId("active-context-domain-status").textContent).toContain("纯大模型");
  });

  it("fires the injected-this-turn pulse only when a turn actually carries active context", () => {
    const { rerender } = render(
      <KdnaRailSection
        turnNonce={0}
        turnKdna={null}
        kdnaPerTurnKnown
        personalContextTrace={{ memory_count: 0, memory_ids: [], ephemeral: false }}
      />,
    );
    expect(screen.queryByTestId("rail-kdna-pulse")).toBeNull();
    rerender(
      <KdnaRailSection
        turnNonce={1}
        turnKdna={null}
        kdnaPerTurnKnown
        personalContextTrace={{ memory_count: 0, memory_ids: [], ephemeral: false }}
      />,
    );
    expect(screen.queryByTestId("rail-kdna-pulse")).toBeNull();
    rerender(
      <KdnaRailSection
        turnNonce={2}
        turnKdna={{ title: "代码评审私规" }}
        kdnaPerTurnKnown
        personalContextTrace={{ memory_count: 0, memory_ids: [], ephemeral: false }}
      />,
    );
    expect(screen.getByTestId("rail-kdna-pulse")).toBeTruthy();
  });

  it("settles the context pulse when evidence changes during the same turn", () => {
    vi.useFakeTimers();
    const { rerender } = render(<KdnaRailSection turnNonce={0} />);
    rerender(<KdnaRailSection turnNonce={1} kdnaPerTurnKnown turnKdna={{ title: "当前判断" }} />);
    expect(screen.getByTestId("rail-kdna-pulse")).toBeTruthy();
    rerender(<KdnaRailSection turnNonce={1} kdnaPerTurnKnown turnKdna={null} readTrace={{ mode: "auto", assets: [] }} />);
    expect(screen.getByTestId("active-context-domain-status").textContent).toContain("本轮未使用领域判断");
    act(() => { vi.advanceTimersByTime(2_500); });
    expect(screen.queryByTestId("rail-kdna-pulse")).toBeNull();
  });
});
