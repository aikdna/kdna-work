// PackDetail — read-only pack detail: 私规点 (axioms/boundaries/value order),
// and the measured baseline (temp-0 deterministic + the variance note).
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { PackDetail } from "./PackDetail";
import { initI18n } from "../i18n";

// Real translations (zh default) so t() interpolates — the measurement note is
// a translated UI string, and the suite-sha line uses interpolation.
initI18n();

vi.mock("../api", () => ({
  packGet: vi.fn(),
}));

import { packGet } from "../api";

const packGetMock = packGet as ReturnType<typeof vi.fn>;

const DETAIL = {
  ok: true,
  name: "code-review",
  vertical: "代码评审",
  version: "0.2.0",
  asset_id: "kdna:pack:code-review",
  description: "代码评审私规",
  scenario_sha256: "81516ca878008e6c79fa736c21e95274006a10dda3e2dec51b996d22bf3f3213",
  asset: {
    title: "代码评审私规",
    highest_question: "这个改动可以合并吗？",
    axioms: [
      { one_sentence: "存在 P0 必须不可合并", full_statement: "只要有一个 P0 级问题，结论必须是不可合并。" },
      { one_sentence: "每条意见标 P0/P1/P2" },
    ],
    boundaries: ["不替作者重写代码"],
    value_order: ["正确性", "证据"],
    patterns: [{ name: "范文-合格评审", text: "结论：不可合并。" }],
    summary: "x",
    language: "zh",
    keywords: ["代码评审"],
  },
  measurement: {
    baseline: "b3-temp0-deterministic",
    method: "jbench-pack-live",
    temperature: 0.0,
    measured_at: "2026-08-05",
    suite_sha256: "81516ca878008e6c79fa736c21e95274006a10dda3e2dec51b996d22bf3f3213",
    evidence: "bench/results/pack-measure-1785917184.json",
    note: "temp-0 deterministic baseline; product parameter temp-0.2 has variance",
    models: [
      { name: "qwen3.5:4b", digest: "sha256:81fb", with_kdna: "4/4", without_kdna: "2/4" },
      { name: "llama3.2:3b", digest: "sha256:dde5", with_kdna: "4/4", without_kdna: "2/4" },
    ],
  },
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("PackDetail", () => {
  it("renders 私规点 (axioms/boundaries/value order) and measurement baseline", async () => {
    packGetMock.mockResolvedValue(DETAIL);
    render(<PackDetail name="code-review" onBack={() => {}} />);
    await screen.findByTestId("pack-detail-axioms");
    expect(screen.getByText(/存在 P0 必须不可合并/)).toBeTruthy();
    expect(screen.getByTestId("pack-detail-boundaries")).toBeTruthy();
    expect(screen.getByTestId("pack-detail-value-order")).toBeTruthy();
    // measurement: both models + the temp-0 honest note + suite sha
    expect(screen.getByText("qwen3.5:4b")).toBeTruthy();
    expect(screen.getByText("llama3.2:3b")).toBeTruthy();
    expect(screen.getByTestId("pack-detail-measurement-note").textContent).toMatch(/temp-0/);
    expect(screen.getByTestId("pack-detail-suite-sha").textContent).toContain("81516ca87800");
  });

  it("expands an axiom full_statement on click", async () => {
    packGetMock.mockResolvedValue(DETAIL);
    render(<PackDetail name="code-review" onBack={() => {}} />);
    const axiom = await screen.findByTestId("axiom-0");
    expect(screen.queryByText(/只要有一个 P0 级问题/)).toBeNull();
    fireEvent.click(axiom);
    expect(screen.getByText(/只要有一个 P0 级问题/)).toBeTruthy();
  });

  it("back button calls onBack", async () => {
    packGetMock.mockResolvedValue(DETAIL);
    const back = vi.fn();
    render(<PackDetail name="code-review" onBack={back} />);
    fireEvent.click(await screen.findByTestId("pack-detail-back"));
    expect(back).toHaveBeenCalled();
  });

  it("hides the measurement section when a pack has no baseline", async () => {
    packGetMock.mockResolvedValue({ ...DETAIL, measurement: undefined });
    render(<PackDetail name="code-review" onBack={() => {}} />);
    await screen.findByTestId("pack-detail-axioms");
    expect(screen.queryByTestId("pack-detail-measurement")).toBeNull();
  });
});

it("failed reads are retryable and an embedded detail owns no second PageShell", async () => {
  packGetMock.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(DETAIL);
  render(<PackDetail name="code-review" embedded onBack={() => {}} />);
  fireEvent.click(await screen.findByTestId("pack-detail-state-retry"));
  await screen.findByTestId("pack-detail-axioms");
  expect(document.querySelectorAll(".page-drag-strip").length).toBe(0);
});
