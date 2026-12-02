// Status details stay in the overview, with a permanent icon-only doorway.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { HudPanel } from "./HudPanel";
import { ResidentHead } from "./ResidentHead";
import { HudFactsProvider } from "../hudFacts";
import i18n, { initI18n } from "../i18n";
import * as api from "../api";

initI18n();

vi.mock("../api", async () => ({
  ...(await vi.importActual<Record<string, unknown>>("../api")),
  subagentsList: vi.fn(),
  getBackgroundTasks: vi.fn(),
  getAutomations: vi.fn(),
  getSessionEnvironment: vi.fn(),
  getInbox: vi.fn(),
  getTasks: vi.fn(),
  getChannels: vi.fn(),
  getConnectors: vi.fn(),
  getSatellites: vi.fn(),
  getMcpServers: vi.fn(),
}));

const handlers = {
  onClose: vi.fn(),
  onOpenPanel: vi.fn(),
  onOpenInbox: vi.fn(),
  onOpenIntegrations: vi.fn(),
};

beforeEach(async () => {
  await i18n.changeLanguage("zh");
  localStorage.clear();
  vi.mocked(api.subagentsList).mockResolvedValue([] as any);
  vi.mocked(api.getBackgroundTasks).mockResolvedValue({
    tasks: [
      { task_id: "bg-1", command: "npm run dev", cwd: "/tmp/w", session_id: "S", started_at: 1, status: "running", exit_code: null },
    ],
    unscoped: 0,
  } as any);
  vi.mocked(api.getAutomations).mockResolvedValue([] as any);
  vi.mocked(api.getSessionEnvironment).mockResolvedValue({
    available: true, path: "/tmp/w", is_repo: true, branch: "main", detached: false,
    changed: 2, insertions: 12, deletions: 3, untracked: 1, upstream: "origin/main", ahead: 1, behind: 0,
  } as any);
  vi.mocked(api.getInbox).mockResolvedValue([
    { id: "i1", state: "pending", session_id: "S", kind: "approval" },
  ] as any);
  vi.mocked(api.getTasks).mockResolvedValue({
    tasks: [], counts: { queued: 0, failed: 0 }, pending: [], running: [],
  } as any);
  vi.mocked(api.getChannels).mockResolvedValue({ channels: [], unsupported: [] } as any);
  vi.mocked(api.getConnectors).mockResolvedValue([] as any);
  vi.mocked(api.getSatellites).mockResolvedValue([] as any);
  vi.mocked(api.getMcpServers).mockResolvedValue([] as any);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

/** The real wiring: ONE provider, TWO renderers (the card and the standing head). */
const harness = ({ hudOpen = false } = {}) => (
  <HudFactsProvider sessionId="S" enabled intervalMs={0}>
    <ResidentHead
      hudOpen={hudOpen}
      onToggleHud={handlers.onClose}
    />
    <HudPanel {...handlers} />
  </HudFactsProvider>
);

const text = (testid: string) => screen.getByTestId(testid).textContent ?? "";

describe("overview doorway", () => {
  it("removes duplicate text while all three facts remain in the overview", async () => {
    render(harness());
    await waitFor(() => expect(text("hud-fact-pending")).toContain("1"));
    expect(text("hud-fact-background")).toContain("1");
    expect(text("hud-fact-changes")).not.toBe("");
    const head = screen.getByTestId("resident-head");
    expect(head.textContent).toBe("");
    expect(within(head).getAllByRole("button")).toHaveLength(1);
    expect(screen.queryByTestId("resident-fact-list")).toBeNull();
    fireEvent.click(screen.getByTestId("hud-toggle"));
    expect(handlers.onClose).toHaveBeenCalledOnce();
  });
  it("the door stays available without a fact provider or conversation history", () => {
    render(<ResidentHead hudOpen={false} onToggleHud={handlers.onClose}/>);
    expect(screen.getByTestId("hud-toggle").getAttribute("aria-expanded")).toBe("false");
    expect(api.getInbox).not.toHaveBeenCalled();
  });
  it("announces when overview is open", () => {
    render(<ResidentHead hudOpen onToggleHud={handlers.onClose}/>);
    expect(screen.getByTestId("hud-toggle").getAttribute("aria-expanded")).toBe("true");
  });
});
