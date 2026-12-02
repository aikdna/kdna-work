import { afterEach, describe, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ResultCard } from "./ResultCard";
import { initI18n } from "../i18n";
import type { ResultData } from "../types";

initI18n();

afterEach(cleanup);

const FULL: ResultData = {
  subject_kind: "video",
  artifact_path: "renders/output.mp4",
  receipt_path: "receipt.json",
  report_path: "report.json",
  gate_result: "passed",
  summary: "gate passed, transitions clean",
  degraded: false,
};

describe("ResultCard", () => {
  it("renders the three-zone card for a video artifact (no review button)", () => {
    const { container } = render(<ResultCard result={FULL} sessionId="s1" />);
    expect(screen.getByTestId("result-card")).toBeTruthy();
    expect(screen.getByTestId("result-preview-video")).toBeTruthy();
    expect(container.querySelector("video")).toBeTruthy();
    expect(screen.getByTestId("result-summary").textContent).toContain("gate passed, transitions clean");
    // minimum field set visible: artifact path + receipt path
    expect(screen.getByTestId("result-artifact-path").textContent).toBe("renders/output.mp4");
    expect(screen.getByTestId("result-receipt-path").textContent).toBe("receipt.json");
    // no approval/review affordance
    expect(screen.queryByText(/审核|批准|通过|拒绝/)).toBeNull();
  });

  it("renders slide preview as an iframe for inline documents, reveal for office binaries", () => {
    const pdf = render(
      <ResultCard
        result={{ ...FULL, subject_kind: "slide", artifact_path: "deck.pdf" }}
        sessionId="s1"
      />,
    );
    expect(pdf.container.querySelector("iframe")).toBeTruthy();

    cleanup();
    const pptx = render(
      <ResultCard
        result={{ ...FULL, subject_kind: "slide", artifact_path: "deck.pptx" }}
        sessionId="s1"
      />,
    );
    expect(pptx.container.querySelector("iframe")).toBeNull(); // office binary → reveal, not iframe
    expect(screen.getByText("打开产物")).toBeTruthy();
  });

  it("renders image preview with a lightbox toggle", () => {
    const { container } = render(
      <ResultCard
        result={{ ...FULL, subject_kind: "image", artifact_path: "poster.jpg" }}
        sessionId="s1"
      />,
    );
    expect(screen.getByTestId("result-preview-image")).toBeTruthy();
    expect(container.querySelector("img.result-image")).toBeTruthy();
  });

  it("deep-dive is collapsed by default and toggles open", () => {
    render(
      <ResultCard result={{ ...FULL, raw_receipt: { reason: "black-frame" } }} />,
    );
    expect(screen.queryByTestId("result-deepdive")).toBeNull();
    fireEvent.click(screen.getByTestId("result-deepdive-toggle"));
    expect(screen.getByTestId("result-deepdive").textContent).toContain("black-frame");
    // governance content is collapsed again on second click
    fireEvent.click(screen.getByTestId("result-deepdive-toggle"));
    expect(screen.queryByTestId("result-deepdive")).toBeNull();
  });

  it("degrades to receipt link + text when the minimum field set is missing", () => {
    const { container } = render(
      <ResultCard result={{ summary: "rendered something", degraded: true }} />,
    );
    expect(screen.getByTestId("result-card-degraded")).toBeTruthy();
    expect(screen.queryByTestId("result-card")).toBeNull();
    expect(container.textContent).toContain("rendered something");
  });

  it("degrades even without the backend flag when a required field is absent", () => {
    // No receipt_path / gate_result / artifact_path → the component must not
    // render a full card (Owner #6-2 硬性).
    render(
      <ResultCard result={{ summary: "just a summary", degraded: false }} />,
    );
    expect(screen.getByTestId("result-card-degraded")).toBeTruthy();
    expect(screen.queryByTestId("result-card")).toBeNull();
  });
});
