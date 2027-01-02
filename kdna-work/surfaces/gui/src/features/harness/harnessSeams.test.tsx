import { createRef } from "react";
import { act, render, renderHook, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../../i18n";
import {
  HarnessLiveStreamSlot,
  HarnessTranscriptHost,
  exportKdnaProposalDirect,
  exportKdnaProposalFromDraft,
  previewTurnCheckpointRewindWithMode,
  useHarnessStreamStore,
  type HarnessConversationContext,
} from "./index";
import type { Item } from "../../types";

describe("features/harness seams", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("buffers text, reasoning, and tool output deltas with subscriber notifications", () => {
    const { result } = renderHook(() => useHarnessStreamStore());
    const listener = vi.fn();
    const unsubscribe = result.current.subscribe(listener);

    act(() => {
      result.current.appendText("hello ");
      result.current.appendText("world");
      result.current.appendReasoning("step 1");
      result.current.appendToolOutput({
        toolCallId: "tc-1",
        name: "run_shell",
        stream: "stdout",
        text: "running tests\n",
      });
    });

    expect(result.current.text).toBe("hello world");
    expect(result.current.hasText).toBe(true);
    expect(result.current.getReasoning()).toBe("step 1");
    expect(result.current.getToolOutput("tc-1")).toBe("running tests\n");
    expect(listener).toHaveBeenCalled();

    act(() => {
      result.current.reset();
    });

    expect(result.current.text).toBe("");
    expect(result.current.hasText).toBe(false);
    expect(result.current.getReasoning()).toBe("");
    expect(result.current.getToolOutput("tc-1")).toBe("");
    unsubscribe();
  });

  it("passes through HarnessTranscriptHost and renders optional TranscriptHarnessSlots", () => {
    const { result } = renderHook(() => useHarnessStreamStore());
    const scrollRef = createRef<HTMLDivElement>();
    const context: HarnessConversationContext = {
      scrollRef,
      stream: result.current,
      sessionId: "sess-1",
      running: false,
      connected: true,
      following: true,
      followLatest: vi.fn(),
      holdPosition: vi.fn(),
      checkpoints: [],
      onTurnChangesRestored: vi.fn(),
      onRefreshCheckpoints: vi.fn(),
      registerJumpHandler: vi.fn(),
    };

    const items: Item[] = [
      { kind: "user", text: "Check safety", ts: 1000 },
      {
        kind: "assistant",
        text: "Checked.",
        ts: 1001,
        kdna: { asset_id: "release.safety", title: "Release Safety", version: "1.0.0", judgment_ids: ["J-01"] },
      },
    ];

    render(
      <HarnessTranscriptHost
        harnessContext={context}
        items={items}
        onApprove={vi.fn()}
        sessionId="sess-1"
        slots={{
          renderKdnaTurnBadge: ({ item }) => (
            <div data-testid="custom-harness-kdna-badge">{item.kdna?.asset_id}</div>
          ),
          liveSlot: <div data-testid="custom-harness-live-slot">live-tail</div>,
        }}
      />,
    );

    expect(screen.getByTestId("custom-harness-kdna-badge").textContent).toBe("release.safety");
    expect(screen.getByTestId("custom-harness-live-slot").textContent).toBe("live-tail");
  });

  it("renders HarnessLiveStreamSlot only when visible and stream has text", () => {
    const { result } = renderHook(() => useHarnessStreamStore());
    const { container, rerender } = render(
      <HarnessLiveStreamSlot stream={result.current} visible={true} />,
    );
    expect(container.firstChild).toBeNull();

    act(() => {
      result.current.appendText("Streaming response");
    });

    rerender(<HarnessLiveStreamSlot stream={result.current} visible={true} />);
    expect(screen.getByText("Streaming response")).toBeTruthy();
  });

  it("dispatches proposal export and mode-aware checkpoint preview requests via sidecar fetch", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        new Response(JSON.stringify({ ok: true, format: "kdna.proposal/1.0.0" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );

    const direct = await exportKdnaProposalDirect({
      out_dir: "/tmp/proposals",
      operations: [{ op: "withdraw", id: "J-01" }],
    });
    expect(direct.ok).toBe(true);
    expect(fetchSpy.mock.calls[0]?.[0]).toContain("/v1/kdna/feedback/export-proposal");

    await exportKdnaProposalFromDraft("prop-1", { out_dir: "/tmp/proposals" });
    expect(fetchSpy.mock.calls[1]?.[0]).toContain("/v1/kdna/feedback/proposals/prop-1/export-proposal");

    await previewTurnCheckpointRewindWithMode("cp-1", "files_and_conversation");
    expect(fetchSpy.mock.calls[2]?.[0]).toContain("/v1/recovery/turn-checkpoints/cp-1/preview");
  });
});
