// RightRail — per-turn attribution in file details (narrative baseline §7 #4).
// Honesty contract under test:
//   · per-turn kdna (from turn_start) overrides the session-level elevation;
//   · a definitive null per-turn kdna hides the trace (nothing injected this turn);
//   · old sidecars (kdnaPerTurnKnown=false) fall back to the session level.
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { RightRail, ArtifactViewer } from "./RightRail";
import * as api from "../api";
import { initI18n } from "../i18n";

initI18n();

vi.mock("../api", async () => {
  const actual = await vi.importActual<Record<string, unknown>>("../api");
  return {
    ...actual,
    getArtifacts: vi.fn().mockResolvedValue([
      { path: "/ws/report.md", name: "report.md", kind: "markdown", size: 10, modified_at: 0 },
    ]),
    readArtifact: vi.fn().mockResolvedValue({ kind: "markdown", content: "hi" }),
    revealArtifact: vi.fn(),
    assistantArtifactBlob: vi.fn().mockResolvedValue("blob:protected-attempt"),
    prepareArtifactDownload: vi.fn().mockResolvedValue("https://public.test/file"),
    getKdnaActivation: vi.fn().mockResolvedValue({ active_record: null, assets: [] }),
    getRoots: vi.fn().mockResolvedValue([]),
    getSettings: vi.fn().mockResolvedValue({
      kdna_injection: {
        policy: "by-model-tier",
        small_tier: { rendering: "compact", models: [] },
        cloud_tier: { rendering: "full" },
      },
    }),
  };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const base = {
  active: true,
  sessionId: "S",
  refreshKey: 0,
  toolNames: [],
  todo: [],
  running: false,
  showArtifacts: true,
  // The judgment fact is the app's now (D6 rev); the rail renders what it is handed.
  kdnaLoad: { state: "ready" as const, record: null },
};

describe("RightRail per-turn attribution trace", () => {
  it("per-turn kdna wins over the session-level elevation", async () => {
    render(
      <RightRail
        {...base}
        turnKdna={{ title: "本回合判断" }}
        kdnaPerTurnKnown
        sessionKdna={{ title: "会话级判断" }}
      />,
    );
    fireEvent.click(await screen.findByTestId("artifact-menu-/ws/report.md"));
    await screen.findByTestId("rail-artifact-trace");
    expect(screen.getByTestId("rail-artifact-trace").textContent).toContain("本回合判断");
    expect(screen.getByTestId("rail-artifact-trace").textContent).not.toContain("会话级判断");
  });

  it("definitive null per-turn kdna hides the trace (nothing injected this turn)", async () => {
    render(
      <RightRail
        {...base}
        turnKdna={null}
        kdnaPerTurnKnown
        sessionKdna={{ title: "会话级判断" }}
      />,
    );
    fireEvent.click(await screen.findByTestId("artifact-menu-/ws/report.md"));
    // The trace must remain absent even inside file details: the backend said this turn
    // carried no injection, even though the ledger shows an active asset.
    expect(screen.queryByTestId("rail-artifact-trace")).toBeNull();
  });

  it("old sidecar (per-turn unknown) falls back to the session level", async () => {
    render(
      <RightRail {...base} kdnaPerTurnKnown={false} sessionKdna={{ title: "会话级判断" }} />,
    );
    fireEvent.click(await screen.findByTestId("artifact-menu-/ws/report.md"));
    await screen.findByTestId("rail-artifact-trace");
    expect(screen.getByTestId("rail-artifact-trace").textContent).toContain("会话级判断");
  });

  it("no attribution anywhere keeps the trace hidden", async () => {
    render(<RightRail {...base} turnKdna={null} kdnaPerTurnKnown sessionKdna={null} />);
    fireEvent.click(await screen.findByTestId("artifact-menu-/ws/report.md"));
    expect(screen.queryByTestId("rail-artifact-trace")).toBeNull();
  });
});


it("private attempt downloads use the authenticated blob reader without private POST actions",async()=>{
 const click=vi.spyOn(HTMLAnchorElement.prototype,"click").mockImplementation(()=>{});
 render(<ArtifactViewer sessionId="p123#member#task#attempt" artifact={{path:"report.md",name:"report.md",kind:"markdown",size:10,modified_at:0}} content={{ok:true,path:"report.md",kind:"markdown",content:"# 实际报告"}} onBack={()=>{}} onReload={async()=>{}} protectedSession pageOwned/>);
 expect(screen.queryByText("打开原件")).toBeNull();
 expect(document.querySelector(".artifact-head")).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:"下载原件"}));
 await waitFor(()=>expect(api.assistantArtifactBlob).toHaveBeenCalledWith("p123#member#task#attempt","report.md"));
 expect(api.prepareArtifactDownload).not.toHaveBeenCalled();expect(api.revealArtifact).not.toHaveBeenCalled();
 await waitFor(()=>expect(click).toHaveBeenCalledTimes(1));click.mockRestore();
});
